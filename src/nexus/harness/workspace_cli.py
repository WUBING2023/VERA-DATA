"""Interactive host registration and review. Source connections are read-only."""
import json
from pathlib import Path
import re

from .databases import principal, path_below, readonly, postgres_readonly, load_tables
from .local import LocalWorkspace, _private_file
from .rulebook import _db, _scope, _valid_specs, apply_approved, infer, review
from ..store import digest


def _label(value):
    # A hostile header must not control the terminal.
    return re.sub(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", " ", str(value))


def _numbers(raw, choices, *, optional=False):
    if not raw and optional:
        return []
    nums=[int(n) for n in re.split(r"[,，\s]+",raw) if n]
    if not nums or len(set(nums))!=len(nums) or any(i<1 or i>len(choices) for i in nums):
        raise ValueError("Invalid selection.")
    return [choices[i-1] for i in nums]


def _name(value, default, used):
    if (not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,63}",value)
            or value.lower().startswith(("pg_","sqlite_","duckdb_","nx_")) or value.lower() in used):
        value=default
    while value.lower() in used:
        value="x"+value
    return value


def _choose_table(tables,ask,say):
    if not tables:
        raise ValueError("No application table.")
    say("可选表   "+"    ".join(f"{i}  {_label(t)}" for i,t in enumerate(tables,1)))
    table,=_numbers(ask("选择一张表，输入序号  ").strip(),tables)
    return table


def _pg_fields(endpoint,ask,say):
    """List explicitly readable fields of physical tables. No connection string in the prompt."""
    match=re.fullmatch(r"@([A-Z][A-Z0-9_]{0,47})(?:/([A-Za-z][A-Za-z0-9_-]{0,63}))?",endpoint)
    if not match:
        raise ValueError("Choose a registered service by name.")
    name,schema=match.groups()
    schema=schema or "public"
    if schema.casefold().startswith("pg_") or schema.casefold()=="information_schema":
        raise ValueError("Application schemas only.")
    with postgres_readonly(name) as con:
        rows=con.execute("""
            SELECT c.relname,a.attnum,a.attname,format_type(a.atttypid,a.atttypmod),
                   coalesce(array_position(k.conkey, a.attnum),0),coalesce(cardinality(k.conkey),0)
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
              JOIN pg_attribute a ON a.attrelid=c.oid
              LEFT JOIN pg_constraint k ON k.conrelid=c.oid AND k.contype='p'
            WHERE n.nspname=%s AND c.relkind='r' AND a.attnum>0
              AND NOT a.attisdropped AND a.attgenerated=''
              AND has_schema_privilege(n.oid,'USAGE') AND has_column_privilege(c.oid,a.attnum,'SELECT')
            ORDER BY c.relname,a.attnum""",(schema,)).fetchall()
    table=_choose_table(sorted({r[0] for r in rows}),ask,say)
    fields=[(i-1,col,kind,None,None,pk) for t,i,col,kind,pk,arity in rows if t==table]
    # Never assert that the visible part of a composite key is unique on its own.
    complete=sum(bool(v[5]) for v in fields)==max(row[5] for row in rows if row[0]==table)
    return {"service":name,"database_schema":schema,"table":table},fields,complete


def _sqlite_fields(root,filename,ask,say):
    file=path_below(root,filename)
    if file.suffix.lower() not in {".sqlite",".sqlite3",".db"}:
        raise ValueError("Only SQLite files in setup.")
    with readonly(file) as db:
        tables=sorted(row[1] for row in db.execute("PRAGMA main.table_list")
                      if row[2]=="table" and not row[1].casefold().startswith("sqlite_"))
        table=_choose_table(tables,ask,say)
        fields=[row for row in db.execute("SELECT * FROM pragma_table_xinfo(?)",(table,)) if not row[6]]
    return {"file":filename,"table":table},fields,True


def _table(root,filename,ask,say):
    src,fields,complete=(_pg_fields(filename,ask,say) if filename.startswith("@")
                         else _sqlite_fields(root,filename,ask,say))
    for i,r in enumerate(fields,1):
        say(f"  {i:2}  {_label(r[1])}  {_label(r[2])}"+("  唯一标识的一部分" if r[5] else ""))
    cols=_numbers(ask("本次允许读取哪些列？输入序号，用逗号分隔  ").strip(),fields)
    primary=[r[1] for r in sorted(fields,key=lambda r:r[5]) if r[5]]
    if not complete or not set(primary)<={r[1] for r in cols}:
        primary=[]
    aliases={}
    for r in cols:
        aliases[r[1]]=_name(r[1],f"field_{r[0]+1}",{a.lower() for a in aliases.values()})
    names=[r[1] for r in cols]
    say("  ".join(f"{i}  {_label(c)}" for i,c in enumerate(names,1)))
    edits=_numbers(ask("允许分析和清洗哪些列？输入上面的序号，留空只读  ").strip(),names,optional=True)
    if set(edits)&{r[1] for r in fields if r[5]}:
        raise ValueError("Cannot clean primary keys.")
    namespaces={v:None for v in aliases.values()}
    say("同一业务编号在多张表中请用相同的英文简称。若编号只在某个站点内有效，站点也须填写。")
    raw=ask("填写编号范围，例如 1=site,2=order，单表无关联可留空  ").strip()
    for pair in re.split(r"[,，\s]+",raw) if raw else []:
        i,ns=pair.split("=")
        key,=_numbers(i,names)
        if key in edits or namespaces[aliases[key]] is not None:
            raise ValueError("An identity cannot be edited or redefined.")
        namespaces[aliases[key]]=ns
    return {**src,"columns":namespaces,
            "primary":[aliases[k] for k in primary],"label":_label(src["table"]),
            "headers":{v:k for k,v in aliases.items()},"labels":{v:_label(k) for k,v in aliases.items()}},[
                aliases[k] for k in edits]


def setup(destination,ask=input,say=print):
    """Create a host config scoped to chosen physical SQLite or PostgreSQL fields."""
    cfg=Path(destination)
    if cfg.suffix.lower()!=".json" or cfg.exists() or cfg.is_symlink():
        raise ValueError("Choose a new JSON configuration file.")
    root=cfg.parent.resolve(strict=True)
    say("选择 SQLite 文件或已登记的 PostgreSQL 服务。原库只读，模型使用选定表头、问题、结构和统计反馈。")
    say("例如 sales.sqlite 或 @SALES/public。请勿在此处输入用户名、密码或连接串。")
    say("请将配置保存在数据的上级目录，用英文或数字填写组织和用途标识，首字符用字母。")
    org=ask("组织标识  ").strip()
    purpose=ask("本次用途  ").strip()
    tables,grants,standards={},{},[]
    while len(tables)<8:
        filename=ask("相对路径或 @服务名/模式"+("，留空结束选表" if tables else "")+"  ").strip()
        if not filename and tables:
            break
        source,editable=_table(root,filename,ask,say)
        key=_name(source["table"],f"table_{len(tables)+1}",{t.lower() for t in tables})
        tables[key]=source
        say(f"已选择 {source['label']}  ·  本地代号 {key}")
        if editable:
            grants[key]=editable
    entries=[(k,c) for k,t in tables.items() for c in t["columns"]]
    if grants and len(tables)>1:
        say("有现成标准库时，请选出待解释的字段和标准表。之后将核对实际数据，并交由审核人决定。")
        for i,(key,col) in enumerate(entries,1):
            say(f"  {i}  {tables[key]['label']} · {tables[key]['labels'][col]}")
        readonly_refs=[k for k in tables if k not in grants]
        for i,k in enumerate(readonly_refs,1):
            say(f"  标准表 {i}  {tables[k]['label']}  ·  {k}")
        while len(standards)<64:
            raw=ask("例如 2?1 表示用标准表 1 解释字段 2。也可指定字段、代码列、含义列，例如 2,5,6。回车结束  ").strip()
            if not raw:
                break
            if "?" in raw or "？" in raw:
                field_no,ref_no=re.split(r"[?？]",raw)
                (src,field),=_numbers(field_no.strip(),entries)
                ref,=_numbers(ref_no.strip(),readonly_refs)
                if field not in grants.get(src,[]):
                    raise ValueError("Choose a granted editable field.")
                standards.append(dict(source=src,field=field,reference=ref))
                continue
            (src,field),(ref,c1),(owner,c2)=_numbers(raw,entries)
            if owner!=ref or field not in grants.get(src,[]) or ref in grants:
                raise ValueError("Dictionary must be a single read-only source.")
            partition={}
            raw=ask("如有本地范围，填写业务列和对应字典列的序号，例如 1=4，其他情况留空  ").strip()
            for part in re.split(r"[,，\s]+",raw) if raw else []:
                (first,u),(second,v)=_numbers(part.replace("=",","),entries)
                if first!=src or second!=ref or u in partition or v in partition.values():
                    raise ValueError("Invalid dictionary scope.")
                partition[u]=v
            standards.append(dict(source=src,field=field,reference=ref,key=c1,value=c2,partition=partition))
    ledger=None
    if grants:
        name=cfg.stem+".rules.sqlite"
        if (root/name).exists() or (root/name).is_symlink():
            raise ValueError("Do not attach a pre-existing policy store in setup.")
        owner=principal()
        if ask(f"将本机身份 {_label(owner)} 登记为新规则库 {name} 的审核人？确认请输入 YES  ").strip()!="YES":
            raise ValueError("No reviewer specified.")
        ledger={"file":name,"reviewers":[owner],"standards":standards}
    workspace=LocalWorkspace.model_validate(dict(sources=tables,writable=grants,organization=org,
                                                  purpose=purpose,rulebook=ledger))
    if ledger and any(x.field not in grants.get(x.source,[]) for x in workspace.rulebook.standards):
        raise ValueError("Missing field grant.")
    if ask("确认本机有权读取选定的列，并允许把选定表头发给已配置的本机模型？输入 YES 保存  ").strip()!="YES":
        raise ValueError("Cancelled by user.")
    snapshots=load_tables(workspace,root)
    with open(cfg,"x",encoding="utf8",opener=_private_file) as stream:
        stream.write(workspace.model_dump_json(indent=2,exclude_none=True))
    return {"status":"configured","tables":{k:len(v.records) for k,v in snapshots.items()},
            "rule_store":ledger["file"] if ledger else None,"source_writes":0}


def rule_status(workspace, root, *, web_actor=None):
    who = principal() if web_actor is None else "web:"+web_actor
    if not workspace.rulebook or who not in workspace.rulebook.reviewers:
        raise ValueError("No reviewer role.")
    tables=load_tables(workspace,root)
    result=[]
    with _db(workspace,root) as db:
        if db is None:
            return result
        for source,field in _valid_specs(workspace,tables):
            scope=_scope(workspace,source,field)
            rows=db.execute("SELECT id,policy,reviewer,snapshot FROM decisions WHERE scope=?",(scope,)).fetchall()
            if not rows:
                continue
            item,_=infer(workspace,tables,source,field)
            for key,policy,reviewer,snapshot in rows:
                if digest([scope,policy,snapshot])!=key:
                    raise ValueError("Invalid decision fingerprint.")
                active=reviewer and reviewer in workspace.rulebook.reviewers
                if reviewer:
                    current="active" if active and policy==item["policy"] and not item["reason"] else "needs_review"
                elif key==item["id"] and not item["reason"] and not any(
                        x[2] in workspace.rulebook.reviewers and x[1]==policy for x in rows):
                    previous=db.execute("SELECT action FROM events WHERE id=? ORDER BY seq DESC LIMIT 1",(key,)).fetchone()
                    current="revoked" if previous and previous[0]=="revoked" else "pending"
                else:
                    continue
                result.append(dict(item,id=key,state=current,batch_changed=item["snapshot"]!=snapshot))
    return result


def instruction(workspace,item):
    rule=item.get("rule",{})
    kind=rule.get("kind")
    if kind=="lookup":
        spec=rule["policy"]
        ref=workspace.sources[spec["reference"]]
        scope="、".join(workspace.sources[item["source"]].labels.get(k,k) for k in spec["partition"])
        return ("按"+scope+"分别查" if scope else "查")+"《"+(ref.label or spec["reference"])+"》，用"+\
               ref.labels.get(spec["key"],spec["key"])+"对应的"+ref.labels.get(spec["value"],spec["value"])+"替换编码"
    if kind=="decimal":
        return "统一千分位和数字格式，保留小数"+("，单位保持 "+rule["unit"] if rule["unit"] else "")
    if kind=="calendar":
        order={True:"日/月/年",False:"月/日/年"}.get(rule.get("order"))
        return "统一为年-月-日"+("，年份在最后的日期按"+order+"读取" if order else "")
    if kind=="trim":
        return "只去掉首尾空白"
    if kind=="uppercase":
        return "统一大写并去掉首尾空白"
    return {"unchanged":"当前格式无需改变", "mixed_units":"单位混用，请先确认换算依据",
            "competing_dictionary_bindings":"有多种对应方式都符合数据，请核对编码适用范围或指定含义列",
            "no_dictionary_binding":"标准表未能覆盖全部记录，请核对编码与适用范围",
            "dictionary_shape":"这张标准表需要指定编码列、含义列及其适用范围",
            "unmapped_value":"标准表缺少部分代码", "incomplete_dictionary":"标准表含空代码或空释义",
            "conflicting_dictionary":"同一范围内存在多种释义", "ambiguous_or_invalid_calendar":"日期有歧义或无效",
            "dictionary_required":"需要指定标准表", "empty_value_policy_needed":"空值处理方式尚未明确"
           }.get(item.get("reason"),"暂时保留原值，需核实格式或含义")


def interactive_review(workspace, root, ask=input, say=print):
    items=[v for v in rule_status(workspace,root) if v["state"]=="pending"]
    for i,item in enumerate(items,1):
        spec=workspace.sources[item["source"]]
        say(f"{i}  {_label(spec.label or item['source'])} · {_label(spec.labels.get(item['field'],item['field']))}"
            f"  {item['changed']} / {item['rows']} 项变化")
        say(_label(instruction(workspace,item)))
        for row in item.get("preview",[]):
            place="、".join(spec.labels.get(k,k)+" "+_label(str(v)) for k,v in row.get("partition",{}).items())
            say("    "+(_label(place)+" · " if place else "")+_label(json.dumps(row["before"],ensure_ascii=False))+" → "+
                _label(json.dumps(row["after"],ensure_ascii=False)))
    if not items:
        return {"action":"no_pending_rules"}
    picks=_numbers(ask("输入本次要批准的序号，逗号分隔。回车不批准  ").strip(),items,optional=True)
    return (review(workspace,root,[item["id"] for item in picks]) if picks else
            {"action":"no_changes","writes_to_source":0})


def cleaned_copy(workspace,root,source):
    if not workspace.allow_row_tables or source not in workspace.sources:
        raise ValueError("Cannot export these rows.")
    tables=load_tables(workspace,root)
    cleaned,applied,issues=apply_approved(workspace,root,tables,sources=[source])
    if issues or not applied:
        return {"status":"review","source":source,"recheck":issues,"reason":
                "rule_changed" if issues else "no_approved_rules"}
    data=cleaned[source]
    return {"status":"candidate","source":source,"snapshot":digest(tables[source].model_dump(mode="json")),
            "published":False,"source_writes":0,"rules":applied,"columns":list(data.fields),
            "rows":[{k:str(v) if type(v) is int and abs(v)>=2**53 else v for k,v in r["data"].items()}
                    for r in data.records]}
