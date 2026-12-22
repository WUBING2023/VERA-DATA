"""Lightweight intent hints. Routing must never grant tools, data, egress or approval."""
from dataclasses import dataclass
import re
import unicodedata


@dataclass(frozen=True)
class Algorithm:
    key: str
    title: str
    benchmark: str
    project: str
    tools: tuple[str, ...]
    hints: tuple[str, ...]

    def public(self):
        return dict(id=self.key, name="Nexus " + self.key.title(), purpose=self.title,
                    benchmark=self.benchmark, tools=list(self.tools))


ALGORITHMS = (
    Algorithm("seek", "发现关联表", "LakeBench", "01-lakebench",
              ("rank_links", "discover_keys"),
              (r"哪(?:张|份|套|本|些).{0,10}(?:表|名册|名单|清单|文件|档案|记录).{0,10}(?:对上|对应|关联|匹配|联接|连接|拼上|补齐)|"
               r"\b(?:which|what) (?:other )?tables?\b.{0,40}\b(?:join|link|match|connect|enrich|augment|reference)\w*\b",
               r"找[^，,。；;]{0,14}(?:表|来源|关联列)|(?:哪个|哪些|哪几|检索|搜索|推荐|发现|寻找).{0,10}(?:表|数据源|数据库|列名)|关联候选|可关联|表推荐|数据湖|找关联键",
               r"哪.{0,5}(?:文件|清单|名单|来源).{0,22}(?:配起来|对上|匹配|关联|拼接)|"
               r"(?:匹配|关联|拼接|连接).{0,6}(?:来源|表|文件).{0,5}(?:哪些|哪几|哪份)",
               r"在哪(?:张|些)表|从哪(?:张|个)表|关联到哪(?:张|些)表|找.{0,5}(?:匹配列|能连接|能拼接)|候选表",
               r"\b(?:joinable|discover tables|table discovery|data lake|find (?:related )?tables|join candidates)\b")),
    Algorithm("clean", "清洗和标准化", "AutoDCWorkflow", "05-autodc",
              ("parse_integer", "normalize_date", "profile_table", "parse_quantity"),
              (r"清洗|清理|去掉.{0,6}(?:逗号|空格)|缺失值|千分位|去逗号|转成(?:数字|数值|整数)|(?:日期|金额|单位|数字|数值|时间|编码).{0,7}(?:标准|归一|规范|统一|转换|纠正)|(?:统一|规范|标准化|修正|转换).{0,8}(?:格式|单位|日期|编码|时间|金额|数字)",
               r"(?:逗号|空格|分隔符).{0,4}(?:去掉|移除|删除)|转(?:为)?(?:整数|数值)|"
               r"(?:年月|年月日|时分秒).{0,5}(?:统一|格式化|规范|调整)",
               r"单位换算|换算成|大小写转换|去除.{0,6}(?:空格|分隔符)|纠正.{0,5}格式|格式统一|"
               r"千位分隔符|(?:统一|格式化|规范|转成|转换).{0,8}(?:年月日|年/月/日|yyyy[-/]mm)|"
               r"(?:日期|时间|金额|数量).{0,7}(?:格式混杂|格式不一|格式混用|多种格式)",
               r"\b(?:clean(?:se|ing)?|normalize|normalise|standardize|standardise|missing values|convert units?|thousands separators?|parse integers?)\b")),
    Algorithm("fuse", "消歧和融合记录", "MaDI-Bench", "02-madi",
              ("vote_labels", "fuse_values", "append_lookup", "vote_with_exceptions"),
              (r"融合|去重|消歧|合并.{0,9}(?:重复|同一|多源|客户|记录|档案)|同一.{0,5}(?:条|人|家|个)|统一.{0,5}(?:档案|主数据|记录)|主数据|字段映射|多数(?:票|表决|意见)|两票|投票|多源冲突",
               r"同义(?:字段|列)|(?:字段|列名).{0,6}(?:对齐|对应)|(?:整合|归并|合并).{0,10}(?:来源|目录|档案|多个系统)|一人多档",
               r"(?:相同|一致|一样|重复).{0,15}(?:只|仅)(?:保留|留)一(?:条|份|个)",
               r"(?:档案|记录|条目|客户|对象|账户|病人).{0,5}(?:重复|多份)|(?:每人|每户|每家).{0,3}(?:只|仅)(?:保留|留)一|"
               r"(?:重复|多份).{0,6}(?:档案|记录|条目|客户|对象|账户)",
               r"\b(?:deduplicat\w*|resolve duplicates?|entity resolution|schema matching|data fusion|majority vote|merge (?:duplicate|customer|records)|conflicting labels)\b")),
    Algorithm("link", "实体链接与图谱更新", "KGI-Bench", "03-kgi",
              ("link_entities", "compare_batches"),
              (r"(?:节点|别名|实体).{0,15}(?:链接|对齐|关联)|"
               r"\b(?:map|link|resolve|align)\b.{0,44}\b(?:graph nodes?|entities|knowledge graph)\b",
               r"知识图谱|图谱|三元组|实体(?:对齐|链接|匹配|关联)|双向唯一|本体(?:映射|对齐)|同名同类型",
               r"(?:别名|实体|对象).{0,10}(?:节点|结点)|(?:链接|对齐|识别|匹配).{0,8}实体",
               r"\b(?:rdf|triples?|knowledge graph|ontolog\w*|link entities|entity (?:alignment|linking)|typed labels)\b")),
    Algorithm("investigate", "跨库调查和多步取数", "DataAgentBench", "07-dab",
              ("probe_relation", "append_lookup", "summarize_groups", "reconcile_totals"),
              (r"跨(?:数据)?库|跨系统|联查|多库|多步|跨源.{0,6}(?:验证|查询|调查|核对|取数)|联合查询|关联.{0,7}(?:分析|核对|调查|统计)|追查|结合.{0,16}(?:库|表).{0,10}(?:统计|核对|分析|查)|(?:仅保留|只看|只统计|筛选).{0,10}(?:非空|有值|有效)|对账",
               r"(?:两|三|多个|不同|各个|2|3)个?(?:系统|数据库|库|数据源).{0,12}(?:核对|查找|比对|分析|调查|统计|查证|追溯)|对比.{0,10}(?:两库|多库)",
               r"(?:联合|结合|核对|比较|对照|比对|综合).{0,10}(?:库|系统).{1,14}(?:库|系统)|"
               r"(?:库|系统).{1,14}(?:库|系统).{0,18}(?:一致|核对|两边|比对|差异|相符|对上)",
               r"\b(?:cross[- ](?:source|database)|multi[- ](?:step|database)|investigate|across databases|reconcile|non[- ]empty)\b")),
    Algorithm("query", "自然语言查库", "BIRD", "08-bird",
              ("extreme_groups", "schema_excerpt", "summarize_groups", "column_stats", "probe_relation"),
              (r"自然语言查库|查库|查询|找出|生成.{0,5}查询|查一下|查出|列出|最高的?|最低的?|多少(?:人|家|条|笔|个|单|次|种|元)?|中位数|求和|平均|分组统计|按.{1,10}(?:统计|汇总|计算)",
               r"(?:谁|哪|找出|列出|给出).{0,22}(?:最多|最少|最大|最小|排名第一|最早|最晚)|"
               r"(?:最多|最少|最大|最小|最早|最晚).{0,8}(?:是谁|是哪|的那|的前)",
               r"\b(?:sql|query|how many|highest|lowest|total|average|median|select|list the|which|what (?:is|was|are)|count)\b")),
    Algorithm("build", "同步与生成目标表", "ELT-Bench", "10-elt",
              ("reconcile_sync", "compare_batches", "reconcile_totals", "dependency_layers", "summarize_groups"),
              (r"增量(?:同步|加载|入库|更新|刷新|写入)|同步|失败重试|(?:构建|生成|更新|刷新|新建|创建).{0,10}(?:宽表|目标表|汇总表|明细表|数据表|事实表|维表)|物化|建表|定期更新|每天更新|每月更新|入仓|装载|数据管道|数仓",
               r"建(?:一|两|多|几|\d+)?张.{0,8}(?:宽表|目标表|汇总表|明细表|数据表|事实表|维表)|"
               r"\b(?:elt|dbt|materialize|upsert|sync(?:hroniz\w*)?|load pipeline|incremental load|(?:create|build) (?:a |the )?(?:target )?table)\b")),
    Algorithm("curate", "训练数据选择与质量评估", "DataPrep-Bench", "06-dataprep",
              ("qa_signals", "rank_training_sources"),
              (r"(?:训练|微调|问答|语料|样本|指令).{0,9}(?:数据|集|质量|选|统计|覆盖|完整性|效果|筛选)|(?:选|筛|推荐|评估|挑).{0,10}(?:训练|问答|语料|样本|微调)|问答对|哪个数据集.{0,8}更适合",
               r"(?:训练|微调).{0,7}(?:适用性|适配度|匹配度)",
               r"\b(?:train(?:ing)? (?:corpus|samples?|sets?|data)|fine[- ]?tun\w*|sample selection|question.answer pairs|proxy coverage|qa quality|instruction data)\b")),
)
_BY_ORIGIN = {a.benchmark: a.key for a in ALGORITHMS}
_BY_ORIGIN.update({"ELT": "build", "DataPrep": "curate"})


def lookup(value: str) -> Algorithm:
    for item in ALGORITHMS:
        if value.casefold() in {item.key, item.benchmark.casefold(), item.project}:
            return item
    raise ValueError(f"Unknown algorithm: {value}")


# Recover a route from an action and a nearby object, even when the question
# uses neither the name of the capability nor that of a particular tool.
# These pairs refine a generic lookup. They cannot authorize an operation.
_ACTION_OBJECT = {
    "seek": (r"哪(?:个|些|里|一)|何处|还有谁|搜寻|查找|"
             r"\b(?:find|identify|discover|locate|which)\b",
             r"(?:系统|来源|数据集|目录|台账|清单|名单|库).{0,14}(?:查到|找到|查出|出现|对上|匹配|有同|对应)|"
             r"\b(?:sources?|tables?|datasets?)\b.{0,24}\b(?:overlap\w*|relat\w*|match\w*|join\w*)\b"),
    "clean": (r"改为|改成|统一(?:成|为|到)?|转(?:换)?[为成]|整理成|解析为|写成|格式化|"
              r"\b(?:cast|convert|parse|format|transform)\b",
              r"整数|整型|数值|小数|年月日|时间戳|标准格式|计量单位|"
              r"\b(?:integers?|whole|decimal|quantit\w*|timestamps?|dates?|numeric)\b"),
    "fuse": (r"合并|归并|合成|整合|保留一|消除|\b(?:merge|unify|consolidate|deduplicate|resolve|combine)\b",
             r"重复|冗余|同一|主档|多条|冲突|不同说法|多份|"
             r"\b(?:duplicat\w*|conflict\w*|multiple records|same entity|inconsistent)\b"),
    "investigate": (r"核对|对一(?:下|对)|互查|对得上|比对|比一比|对比|勾稽|查差异|一致[吗么]|"
                    r"\b(?:check|reconcile|compare|match|track|verify|across)\b",
                    r"(?:两|三|多|不同|另一|两个|各|[2-9])(?:个|家|张|份|套|批|边|组)?"
                    r"(?:系统|数据[源集库]|表|流水|清单|记录|文件|平台|台账|账本|库)|"
                    r"\b(?:(?:two|several|multiple|different|[2-9]) (?:databases?|systems?|sources?|ledgers?|stores?)|"
                    r"cross.source|cross.database)\b"),
    "query": (r"有几|剩几|共几|算算|共有|统计|数一数|数一遍|合计|求出",
              r"几(?:笔|份|条|个|家|款|位|张|人|单|次|台|套|件|组|批|种|所)|数量|笔数|总量|总额|总数|记录数"),
    "build": (r"加载|写[入到进]|追加|导入|灌入|落到|回填|推送|汇入|"
              r"\b(?:populate|append|refresh|load|ingest|materialize)\b",
              r"仓库|数据仓|目标表|汇总表|事实表|维表|目标库|分区表|数据集市|"
              r"\b(?:warehouse|destination|partition|target table|data mart)\b"),
}


def _paired_position(text, key):
    if key not in _ACTION_OBJECT:
        return None
    action, obj = _ACTION_OBJECT[key]
    for sentence in re.finditer(r"[^。；;!?\n]+", text):
        part = sentence.group()
        action_match, object_match = re.search(action, part), re.search(obj, part)
        if action_match and object_match and abs(action_match.start()-object_match.start()) <= 72:
            return sentence.start() + min(action_match.start(), object_match.start())
    return None


def classify(question: str) -> dict:
    """Return preferences. Generic or unsupported questions stay with the general planner."""
    if not isinstance(question, str) or not question.strip() or len(question) > 4000:
        raise ValueError("Provide a question of 1–4000 characters.")
    text = unicodedata.normalize("NFKC", question).casefold()
    text = re.sub(r"(?:不要|无需|不用|不必|禁止|不需要|do not |don't |without )[^，,。；;\n]{0,60}", " ", text)
    found = []
    for item in ALGORITHMS:
        hits = [m for rule in item.hints for m in re.finditer(rule, text)]
        if item.key == "query":
            hits = [m for m in hits if m.group() != "找出" or
                    not re.match(r"[^，,。；;]{0,14}(?:表|来源|关联列)", text[m.end():])]
        if hits:
            # Do not echo arbitrary user text, table names, or row values into audits.
            found.append((min(m.start() for m in hits), item))
    if not any(item.key != "query" for _, item in found):
        seen = {item.key for _, item in found}
        for item in ALGORITHMS:
            if item.key not in seen and (start := _paired_position(text, item.key)) is not None:
                found.append((start, item))
    # A graph update, table search or training-set task can mention generic SQL terms.
    # Retain a separate SQL step only if the request really calls for one.
    if len(found) > 1 and not re.search(
            r"sql|另查|再查|分别查|查询|查库|统计|求和|中位数|汇总|计算|多少|最[高低多少大小]|how many|aggregate|group by|highest|lowest", text):
        found = [x for x in found if x[1].key != "query"]
    if any(item.key == "link" for _, item in found) and not re.search(r"同步|入库|建表|物化|目标表|数仓|dbt|pipeline", text):
        found = [x for x in found if x[1].key != "build"]
    ordered = [x[1] for x in sorted(found, key=lambda p: p[0])]
    # Multi-source coordination is primary when present. The remaining methods are hints.
    primary = next((a for a in ordered if a.key == "investigate"), None)
    if primary is None:
        primary = next((a for a in reversed(ordered) if a.key != "query"), ordered[0] if ordered else None)
    if ordered and re.search(r"(?:再|然后|最后|随后|接着|\bthen\b|\bfinally\b)", text):
        primary = ordered[-1]
    elif any(a.key == "build" for a in ordered) and re.search(
            r"建表|入仓|(?:生成|刷新|新建|构建|物化|写入).{0,14}(?:表|仓)|\b(?:materialize|build a target table)\b", text):
        primary = lookup("build")
    return {"primary": primary.key if primary else None,
            "name": primary.public()["name"] if primary else None,
            "purpose": primary.title if primary else None,
            "benchmark": primary.benchmark if primary else None,
            "suggestions": [a.key for a in ordered],
            "tools": list(dict.fromkeys(t for a in ordered for t in a.tools))}


def prioritize(methods, routing):
    order = {name: i for i, name in enumerate(routing["tools"])}
    return sorted(methods, key=lambda m: order.get(m.name, len(order)))


def performed(trace):
    """Verified, attributed calls only. Shared operators retain their own origin."""
    return list(dict.fromkeys(_BY_ORIGIN[t["origin"]] for t in trace
                              if t.get("origin") in _BY_ORIGIN and t.get("usable") and t.get("result_handle")))


def contributing(trace):
    """Trace only ancestors of the returned handles; discard detours and failed branches."""
    required = {row["result_handle"] for row in trace if row.get("deliverable") and row.get("result_handle")}
    used = []
    for row in reversed(trace):
        if row.get("result_handle") in required and row.get("usable"):
            required.update(row.get("handles", []))
            used.append(row)
    return performed(reversed(used))
