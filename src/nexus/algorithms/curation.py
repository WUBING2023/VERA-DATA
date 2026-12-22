"""Portable DataPrep-Bench quality panels. Features, not answer-key checks.

Specialist rules from utility2_special/utility2_math. The only fitted signal is
the medicine coefficient vector from the near5000 training reference panel.
"""
import math
import re
import unicodedata
from collections import Counter

CONFIG = {
"science": (
    """atom electron proton compound reaction ion bond molecule molecular
    chemical acid gas concentration equilibrium solution mass energy heat
    temperature force gravity velocity acceleration momentum pressure field
    electric circuit current magnetic radiation photon wavelength frequency
    optical quantum planet star space cell protein organism bacteria gene
    genetic DNA evolution enzyme experiment measurement theory equation
    derivative integral polynomial angle triangle radius matrix vector
    probability variable distribution algorithm complexity material liquid
    原子 电子 质子 反应 离子 分子 化学 气体 浓度 平衡 溶液 质量 能量 温度 重力
    速度 动量 压力 电路 电流 磁场 辐射 光子 波长 频率 光学 量子 行星 恒星 细胞
    蛋白 生物 细菌 基因 进化 实验 测量 理论 方程 导数 积分 多项式 三角 半径
    矩阵 向量 概率 变量 分布 算法 材料 液体""",
    r"\\boxed|[=≈]\s*[\d\-\\]|(?:\b(?:is|equals|approximately)\b|等于|约为)\s*[-+\d]"),
"medicine": (
    """patient woman man symptom clinical diagnosis diagnostic differential
    disease syndrome disorder history pain fever severe acute chronic
    examination test investigation laboratory imaging blood heart lung liver
    kidney brain nerve muscle fracture injury bleeding inflammation infection
    cancer tumor diabetes pregnancy child tissue anatomy genetic immune
    hospital physician surgery procedure therapy treatment medication dose
    drug antibiotic risk prognosis complication trial prevention management
    患者 病人 症状 临床 诊断 鉴别 疾病 综合征 病史 疼痛 发热 严重 急性 慢性
    检查 检验 影像 血液 心脏 肺 肝 肾 脑 神经 肌肉 骨折 损伤 出血 炎症 感染
    癌症 肿瘤 糖尿病 怀孕 儿童 组织 解剖 遗传 免疫 医院 医生 手术 治疗
    药物 剂量 抗生素 风险 预后 并发症 试验 预防""",
    r"\b(?:diagnosis|most likely|consistent with|indicative of|recommend\w*|indicated|preferred treatment)\b|诊断|提示|建议|治疗方案"),
"finance": (
    """accounting finance financial market company firm investor management
    business industry economy economic inflation price currency exchange bank
    interest rate yield bond share stock equity dividend option futures
    investment portfolio capital loan borrowing debt credit liability liabilities
    asset payment cash flow cost expense revenue profit net earnings return
    growth balance statement tax audit income insurance regulation risk
    collateral discount present depreciation valuation transaction trade
    会计 金融 财务 市场 公司 企业 投资 管理 商业 行业 经济 通胀 价格 货币
    汇率 银行 利息 利率 收益 债券 股份 股票 股权 股息 期权 期货 组合 资本
    贷款 借款 债务 信用 负债 资产 支付 现金 流量 成本 费用 营收 利润 净额
    增长 余额 报表 税 审计 收入 保险 监管 风险 抵押 折现 现值 折旧 估值 交易""",
    r"\d\s*[%元]|[$¥]\s*\d|=\s*[-+\d]|\b(?:positive|negative|neutral|bullish|bearish|debit|credit|increase|decrease)\b|借记|贷记|上涨|下跌|利好|利空|中性"),
"law": (
    """court judge judgment legal law judicial justice appeal supreme ruling
    trial evidence claim motion procedure civil criminal crime defendant
    plaintiff defendant prosecution lawyer attorney statute section article
    constitution amendment code regulation jurisdiction authority government
    international treaty convention right freedom obligation prohibited
    contract lease provision clause agreement party parties breach damages
    enforceable liability negligence property patent copyright labor employee
    discrimination violation privacy protection consent penalty sentence
    法院 法官 判决 法律 司法 正义 上诉 裁定 审判 证据 请求 程序 民事 刑事 犯罪
    被告 原告 起诉 律师 法规 法条 条款 宪法 修正 法典 管辖 政府 国际 条约 公约
    权利 自由 义务 禁止 合同 租赁 规定 协议 当事人 违约 损害 赔偿 执行 责任
    过失 财产 专利 著作权 劳动 员工 歧视 违反 隐私 保护 同意 处罚 刑罚""",
    r"\b(?:yes|no|true|false|entails|contradicts|liable|guilty|permitted|required|prohibited|unlawful|enforceable|violation)\b|合法|违法|构成|不得|应当|承担|可以|不可以"),
}
RELATIONS = [re.compile(p) for p in [
    r"\b(?:because|since|due to|caused by|reason)\b|因为|由于|原因",
    r"\b(?:therefore|thus|hence|implies|consequently|as a result)\b|因此|所以|从而|导致",
    r"\b(?:if|unless|provided that|assuming|given that)\b|如果|假设|除非|条件",
    r"\b(?:however|whereas|unlike|in contrast|compared|instead|rather than)\b|然而|相比|不同|相反",
    r"\b(?:incorrect|unlikely|does not|cannot|rule out|inconsistent|exclude)\b|不正确|不符合|排除|不能",
    r"\b(?:according to|based on|under the|by definition|applying|evidence|indicates)\b|根据|依据|表明|按照|证据",
    r"\b(?:verify|confirm|check|test whether|substitute|calculate|solve)\b|[=≈≤≥]|验证|检查|计算|代入",
]]
GENERIC = re.compile(r"\b(?:correct (?:answer|option)|(?:the|final) answer|in conclusion)\b|答案|综上|结论")
FENCE = re.compile(r"\x60{3}.*?(?:\x60{3}|$)",re.S)
TERMS = {d:set(s.lower().split()) for d,(s,_) in CONFIG.items()}
HAN = re.compile("|".join(sorted({w for terms in TERMS.values()
                    for w in terms if not w.isascii()},key=lambda w:(-len(w),w))))
CONCLUSIONS = {d:re.compile(p) for d,(_,p) in CONFIG.items()}
def clip(s):
    s=unicodedata.normalize("NFKC",FENCE.sub("",s)).strip().lower()
    return s if len(s)<=2048 else s[:1024]+"\n"+s[-1024:]


def specialist_pair(q,a,domains):
    q,a=clip(q),clip(a)
    if not q or not a:
        return {d:(0.,0,0,0) for d in domains}
    qa=q+"\n"+a
    words=set(re.findall("[a-z]+",qa))
    words.update([w[:-1] for w in words if w.endswith("s")])
    if not qa.isascii():
        words.update(HAN.findall(qa))
    k=sum(p.search(a) is not None for p in RELATIONS)
    edges=a if len(a)<=512 else a[:256]+"\n"+a[-256:]
    common=bool(re.fullmatch(r"[\(\[]?[a-j][\)\].]?",a) or GENERIC.search(edges))
    result={}
    for d in domains:
        h=len(TERMS[d]&words)
        c=int(common or bool(CONCLUSIONS[d].search(edges)))
        result[d]=((1+h)/(4+h)*(1+k)/(3+k)*(1+c)/2,h,k,c)
    return result



OP = re.compile(
    r"(?<![=<>!])=(?!=)|[≤≥≠≈∝±×÷∑∫√∞]"
    r"|(?<=[0-9a-z)\]}])\s*[+*/^<>]\s*(?=[(0-9a-z{\-\\])"
    r"|(?<=\d)\s*-\s*(?=\d)"
    r"|\\(?:d?frac|tfrac|sqrt|cdot|times|div|binom|sum|prod|int|lim|"
    r"leq?|geq?|neq?|equiv|approx|pmod|sin|cos|tan|log|ln|implies)\b"
)
TOPIC = re.compile(
    r"\b(?:equation|integer|algebra|root|polynomial|divisible|remainder|"
    r"prime|triangle|circle|area|volume|angle|probability|count|ratio|"
    r"percentage|sum|product|fraction|integral|derivative|limit|vector|"
    r"matrix|theorem|prove|calculate|compute|evaluate|how many|how much)s?\b"
    r"|方程|整数|多项式|三角|圆|面积|体积|概率|比例|百分|分数|积分|导数|极限|"
    r"向量|矩阵|定理|证明|计算|多少", re.I)



def ending(a):
    marker = a.rfind(r"\boxed{")
    if marker >= 0:
        sub = a[marker+7:]
        depth = 1
        for i, c in enumerate(sub):
            depth += (c == "{") - (c == "}")
            if depth == 0:
                if sub[:i].strip():
                    return 1.
                break
    tail = a[-256:]
    if re.search(r"(?:the answer is|final answer is|答案是)\s*\S", tail, re.I):
        return .75
    return .5 if re.search(r"[0-9]", tail) else .25


def math_pair(q, a):
    q = unicodedata.normalize("NFKC", q).lower()
    a = unicodedata.normalize("NFKC", FENCE.sub("", a)).strip()
    relevance = (1. if TOPIC.search(q) or OP.search(q)
                 else .5 if re.search(r"\d", q) else .25)
    text = re.sub(r"\s+", " ", a.lower())
    # Do not allow multiple operators within one short expression to
    # dominate. Use the first match then require a 24-character separation.
    patterns = set()
    stop = 0
    for m in OP.finditer(text):
        if m.start() < stop:
            continue
        context = text[max(0, m.start()-12):m.end()+12]
        if not re.search(r"[0-9]|\\[a-z]+|\b[a-z]\b", context):
            continue
        patterns.add(re.sub(r"\s+", "", context))
        stop = m.end()+24
    n = len(patterns)
    end = ending(a)
    return relevance*end*math.log1p(n), n, end




MEDICINE = (-4.400884390920995, 8.927132158781799, 0.0, 0.0)


def signals(metrics, domain, coefficients=None):
    """The panel rule or the fixed, reference-trained, adaptive selector."""
    if domain not in {"medicine", "math", "science"}:
        raise ValueError("unsupported_panel")
    for sample in metrics:
        score = sample[0]
        if domain == "medicine":
            _, hits, relations, conclusion = sample
            features = [1, (1+hits)/(4+hits), (1+relations)/(3+relations), (1+conclusion)/2]
            coeff = MEDICINE if coefficients is None else coefficients
            z = sum(a*b for a,b in zip(coeff,features,strict=True))
            score = 1/(1+math.exp(-z))
        if not math.isfinite(score) or score<0:
            raise ValueError("invalid_signal")
        yield float(score)


def panel_score(metrics, domain, coefficients=None):
    values = list(signals(metrics, domain, coefficients))
    if not values:
        raise ValueError("empty_panel")
    return math.sqrt(math.fsum(values)/len(values))


def _tokens(text):
    norm = unicodedata.normalize("NFKC", text).casefold()
    tokens = re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", norm)
    return Counter(tokens[:2048])


def _dot(a,b):
    if len(a)>len(b):
        a,b = b,a
    mag = math.sqrt(sum(n*n for n in a.values())*sum(n*n for n in b.values()))
    return sum(n*b.get(k,0) for k,n in a.items())/mag if mag else 0.0


def panel(rows, question, answer, *, domain, reference=()):
    if not rows:
        raise ValueError("empty_panel")
    from .coverage import coverage
    if domain not in {"medicine","math","science","general"}:
        raise ValueError("unknown_domain")
    pairs = [(str(row.get(question) or "").strip(),str(row.get(answer) or "").strip()) for row in rows]
    full = [(q,a) for q,a in pairs if q and a]
    signal = 0.
    if full and domain != "general":
        raw = [math_pair(q,a) if domain=="math" else specialist_pair(q,a,[domain])[domain] for q,a in full]
        signal = panel_score(raw,domain)
    distinct = len(set(q.casefold() for q,a in full))
    quality = dict(rows=len(rows), complete=len(full), unique_prompts=distinct, panel=domain,
                   missing=len(rows)-len(full), duplicate_prompts=len(full)-distinct)
    if domain!="general":
        quality.update(quality_signal=signal, score=signal*math.sqrt(distinct/len(rows)))
    else:
        quality.update(score=distinct/len(rows))
    if reference:
        if len(reference)*len(rows)>200000:
            raise ValueError("reference_budget")
        bank = [_tokens(q) for q,a in full]
        cov = coverage([max((_dot(_tokens(x),vec) for vec in bank),default=0.0) for x in reference])
        quality.update(proxy_coverage=cov,score=quality["score"]*cov)
    return quality
