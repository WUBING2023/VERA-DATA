"""Output restrictions shared with local readers that do not load an LLM."""
import re


def _summary_only(text):
    return bool(re.search(
        r"(?:不要|禁止|不得|别|不能|不允许|不需要|不用)(?:返回|交付|给出|暴露|输出|显示|提交|列出)?"
        r"(?:任何|原始|逐行|每一?条|全部)?(?:明细|原始行|单行|行数据|每一?行|逐行结果)|"
        r"(?:仅|只)(?:需|要|交|给|看|交付|返回|输出|提供|提交|显示)?(?:按组|分组)?汇总|"
        r"\b(?:no (?:rows|details)|(?:only |submit only )(?:the )?(?:totals|summary)|"
        r"(?:summary|totals) only|(?:do not|don't|never) (?:return|show|include|deliver|display) "
        r"(?:any |the |individual |raw |all )*(?:rows|records|details))\b", text, re.I))
