from nexus.algorithms import work_evidence as buyer, offer_windows as offers


def states(words):
    return {r["factor"]:r["disposition"] for r in buyer.buyer_evidence(
        "小段","销售同事：您可以当场决定，预算已批。"+chr(10)+"小段："+words)}


def test_speaker_not_quoted_sales_promise():
    assert states("预算还没有批。我没有决策权。我们需要主任签字。我们不需要这套新设备。") == {
        "Budget":"opposed","Authority":"opposed","Need":"opposed","Timeline":"unknown"}
    assert states("我们需要领导批准。")["Need"]=="unknown"
    assert states("我不需要等领导批准。")["Authority"]=="unknown"
    assert states("我们需要安装巡检设备。")["Need"]=="supported"
    assert states("我有最终决策权。但是预算不足。")["Authority"]=="supported"
    assert states("预算已批，但资金还没到位。")["Budget"]=="conflict"
    assert states("费用没有超出预算。")["Budget"]=="supported"
    assert states("超出预算了。")["Budget"]=="opposed"
    for text in ("预算已经批准了吗？","如果预算已批。","对方说预算不足。","并非预算不足。"):
        assert states(text)["Budget"]=="unknown"


def test_waiting_period_deadline_and_negative_offer():
    title="北山检修服务"
    clause=offers.windows("《北山检修服务》在购买后30天内有效。")
    assert [(x["days"],x["anchor"],x["mode"]) for x in clause]==[(30,"purchase","maximum")]
    assert offers.windows("《北山检修服务》在激活至少2周后才可享受。")[0]["mode"]=="minimum"
    assert not offers.windows("《北山检修服务》在购买或激活后30天内有效。")
    assert offers.proposals("我已安排北山检修服务。您还有任何问题吗？",[title])==[(title,1)]
    for message in ("我们没有安排北山检修服务。","我们不能提供北山检修服务。","建议取消北山检修服务。",
                    "能否安排北山检修服务？","暂不安排北山检修服务。"):
        assert not offers.proposals(message,[title])


def test_a_denial_or_request_is_not_a_commitment_in_either_language():
    for prefix in ["我未","我们还没为客户","无法","并不是已经","我不愿意","否认已","我不打算给您",
                   "未曾向您承诺","客户要求我们","请帮忙","没能及时为您"]:
        assert not offers.proposals(prefix+"安排上门保养服务。",["上门保养服务"]),prefix
    for prefix in ["We didn't ","They haven't yet ","We are unable to ","The customer requested we ",
                   "We refuse to ","Please ","We didn’t "]:
        assert not offers.proposals(prefix+"arrange Golden Leaf Service.",["golden leaf service"]),prefix
    for sentence in ["地址未变，我已安排上门保养服务。","贵方设备尚未激活，但我已提供上门保养服务。",
                     "我推荐上门保养服务。不需要预约。"]:
        assert offers.proposals(sentence,["上门保养服务"])==[("上门保养服务",1)]
    assert offers.proposals("No confirmation yet. We have now scheduled Golden Leaf Service.",
                            ["golden leaf service"])==[("golden leaf service",1)]
