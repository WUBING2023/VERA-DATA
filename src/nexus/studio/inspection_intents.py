"""Read-only, whole-snapshot questions. Unconsumed text is never ignored.

This is a small grammar for offline use. Agents may bind columns and keys,
not invent an entity filter the underlying evidence check would ignore.
"""
from __future__ import annotations
import re
import unicodedata


def compact(text):
    text=unicodedata.normalize("NFKC",str(text)).casefold().strip()
    text=re.sub(r"[\s，。?？,、！!.]+","",text)
    text=re.sub(r"^(?:请你|麻烦你|麻烦|请|能不能|能否|可以|能|please)?(?:帮我|帮忙|给我|替我)?","",text)
    return re.sub(r"(?:好吗|可以吗|谢谢你|谢谢|一下吧|一下|吗|吧|呢)$","",text)


_VERIFY=r"(?:看看|查查|查一下|核查|核对|检查|看一下|看下|核实|复核|判断|分析|查验|对照|确认)(?:一下|下)?"
_PEOPLE=r"(?:每一?(?:个|位)|各(?:位|个)?|全部|所有(?:的)?)(?:客户|买家|买方|线索)"
_RECENT=r"(?:最后|最近|最新)(?:的)?(?:一条|一次|一通|一份)?(?:的)?(?:通话|沟通|对话|谈话|沟通记录|交流|联络|电话)"
_CHECKS={
    "workload":(
        r"(?:按|分)(?:经办人|客服|员工)(?:分别)?(?:核对|统计|列出|整理|计算|汇总)"
        r"(?:经手|处理|参与)(?:的)?工单数(?:有|有效|可)计时(?:的)?工单数(?:和|与|及)?平均处理时长",
        r"(?:截至|截止)(?:到)?\d{4}-\d\d-\d\d(?:前)?(?:过去|近|此前)\d{1,3}个?(?:月|季度)"
        r"(?:经手|处理|参与)(?:超过|少于|至少|最多)\d{1,5}(?:张|个|件|笔)?工单的"
        r"(?:经办人|客服|员工)(?:中|里)?(?:谁|哪个人|哪位)?(?:的)?平均处理时长(?:最短|最长|最低|最高)",
        r"(?:show|list|compute|summarize)?(?:case|ticket)counts?(?:and)?timed(?:case|ticket)counts?"
        r"and(?:average|mean)handletime(?:by|per)(?:agent|worker|employee)",
    ),
    "conversations":(
        rf"(?:{_VERIFY})?{_PEOPLE}的?{_RECENT}(?:记录)?(?:里|中|中的|里的|时的|的)?"
        r"(?:预算(?:与|和)?(?:决策权|决定权)需求(?:和|与|及)?(?:时间(?:要求|表|安排)?|期限|时限)|bant(?:条件|情况|信息)?)",
        rf"根据{_PEOPLE}的?{_RECENT}(?:记录)?{_VERIFY}(?:各项)?bant(?:条件|情况|信息)?",
        r"(?:review|verify|check)bant(?:evidence)?(?:in|for|from)(?:the)?(?:latest|last)"
        r"(?:conversation|call|discussion)(?:for|of|with)(?:each|every)(?:buyer|customer|lead)",
    ),
    "milestones":(
        rf"(?:逐笔|逐个|分别)?(?:{_VERIFY})?(?:所有|全部|每笔|各个|每个)?商机(?:的)?"
        r"(?:当前|登记|记录|所处)?阶段(?:和|与|跟)(?:当前|实际|最新)?(?:任务|工作)(?:的)?(?:进度|进展)"
        r"(?:(?:是否|是不是|有无)?(?:一致|匹配|相符|出入|偏差|不一致))?",
        r"(?:review|check|compare)(?:all|each|every)?(?:opportunity|deal)stages?"
        r"(?:with|against|vs)(?:actual|current|latest)?tasks?(?:progress|history|activity)",
    ),
    "offers":(
        rf"(?:逐条|逐单)?(?:{_VERIFY})?(?:所有|各项|每条|全部)?(?:客服|员工)(?:的)?(?:承诺|服务承诺|推荐)"
        r"(?:的时间)?(?:是否|有没有|有无|是不是)?(?:超过|超出|符合|满足|违反|还在|与|和)?"
        r"(?:相应|对应)?(?:制度|条款|政策|规定)(?:中的|规定|约定|的|规定的)?"
        r"(?:服务)?(?:时限|期限|有效期|时段)(?:内|一致|相符)?",
        r"(?:check|compare|review)(?:all|each|every)?(?:service|staff|agent)(?:offers?|promises?)"
        r"(?:against|with)(?:the)?policy(?:windows?|deadlines?|timewindows?)",
    ),
    "discounts":(
        rf"(?:逐单|逐笔)?(?:{_VERIFY})?(?:全部|所有|每笔|每个|各)?(?:订单的?|单据的?)?(?:实际)?折扣"
        r"(?:是否|有没有|是不是)?(?:符合|达到|满足|与|和)(?:(?:制度|规则|政策)(?:规定的|要求的|的|规定)?)?"
        r"(?:折扣)?(?:档位|分档|阶梯|标准|要求)(?:一致|相符)?",
        r"(?:verify|check|compare)(?:all|each|every)?(?:actual|order)?discounts?(?:against|with)"
        r"(?:the)?(?:policy)?(?:discount)?(?:bands|tiers|rules)",
    ),
    "funds":(
        r"(?:帮我)?(?:按|使用|用)(?:每月(?:的)?最后(?:一次|一笔|一个|一条)|月末|月底)"
        r"(?:的)?(?:报价|收盘价|价格)(?:算一下|计算|估算|算算|算出|统计|算)?"
        r"(?:每个|每只|各|所有|全部)(?:标的|指数|基金)(?:的)?(?:按月|每月)?(?:等额|定额)定投(?:的)?收益率",
        r"(?:calculate|compute)(?:monthly)?(?:equal|fixed)(?:amount)?(?:contribution|investment)"
        r"returns?for(?:all|each|every)(?:funds?|indices|index|instruments?)usingmonthendprices",
    ),
    "desk_shares":(
        r"(?:按|分)(?:作者|记者|撰稿人)(?:编号)?(?:分别)?(?:统计|估算|估计|列出|计算)(?:各|每个|不同)"
        r"(?:新闻)?(?:主题|类别|栏目)(?:的)?(?:文章|新闻|稿件)?(?:篇数|数量)(?:和|及|与)?(?:占比|比例)",
        r"(?:show|estimate|count)(?:the)?(?:article|story)(?:counts?|totals?)and(?:shares?|proportions?)"
        r"by(?:author|writer)and(?:topic|desk|category)",
    ),
    "desks":(
        r"(?:根据|按|结合|基于|用)(?:英文)?(?:文章|新闻)?标题(?:加|及|与|和|跟)(?:新闻|文章)?(?:摘要|导语)"
        r"(?:分类并|分别)?(?:估算|估计|数一数|统计|算算|算一下|计算)(?:一下)?(?:每个|各类|各个|每类|各|不同)"
        r"(?:新闻)?(?:主题|类别|版面|栏目|板块)(?:的|下|里|分别|下的)?"
        r"(?:文章数|新闻数|数量|篇数|文章篇数|新闻篇数|有多少篇(?:文章|新闻)?|有几篇(?:文章|新闻)?)",
        r"(?:estimate|count|group)(?:the)?(?:numberof)?(?:articles|stories|news)(?:by|per)(?:desk|category|topic)"
        r"(?:from|using)(?:their)?(?:titles|headlines)and(?:leads|summaries)",
    ),
}


def intent(request,specs):
    text=compact(request)
    if not text or len(text)>160:
        return None
    hits=[k for k,(_,_,_,_,example,_) in specs.items() if text==compact(example)
          or any(re.fullmatch(rx,text) for rx in _CHECKS.get(k,()))]
    return hits[0] if len(hits)==1 else None
