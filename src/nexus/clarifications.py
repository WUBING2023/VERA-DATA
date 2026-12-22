from .contracts import ClarificationRequest, Proposal
from .governance import links_for
from .relationships import relationship_id
from .store import digest


def expert_choices(rounds: list[dict], evidence: dict[str, dict]) -> dict[tuple[str, str], str]:
    choices = {}
    for turn in rounds:
        for answer in turn["answers"]:
            candidate = answer.get("candidate")
            if candidate:
                left, right = candidate["left"]["source"], candidate["right"]["source"]
                choices[left, right] = candidate
    return {pair: candidate["id"] for pair, candidate in choices.items()
            if candidate.get("reachable_scope") == evidence.get(candidate["id"], {}).get("reachable_scope")}


def expert_conflicts(proposal: Proposal, rounds: list[dict], evidence: list[dict]) -> list[str]:
    used = {(link.left.source, link.right.source): relationship_id(link)
            for link in links_for(proposal)}
    return [f"计划仍需采用已记录的业务关联 {key}，或请专家重新确认。"
            for pair, key in expert_choices(rounds, {item["id"]: item for item in evidence}).items() if used.get(pair) != key]


def questions_for(run: dict) -> list[dict]:
    if run["state"] != "needs_mapping_review":
        return []
    evidence = {item["id"]: item for item in run.get("join_evidence", [])}
    prior = expert_choices(run.get("clarifications", []), evidence)
    questions = []
    for review in run.get("join_review", []):
        selected = evidence[review["id"]]
        left, right = selected["left"]["source"], selected["right"]["source"]
        missing_scope = review["reason"] == "missing_relationship_constraint"
        if prior.get((left, right)) == selected["id"] and not missing_scope:
            continue
        text = f"{left} 与 {right} 应按哪个业务键关联？请说明编号的含义或核实依据。"
        if review["reason"] == "insufficient_overlap":
            text = f"{left} 与 {right} 的匹配覆盖不足。请核实该业务键和未匹配记录的含义。"
        elif review["reason"] == "ambiguous_entities":
            text = f"{left} 与 {right} 有多个相似实体。请确认名称和分组字段，并说明如何处置无法区分的记录。"
        elif review["reason"] == "conflicting_validity":
            text = f"{left} 与 {right} 的生效记录存在冲突或无效日期。请核实时间口径及异常的处置。"
        elif review["reason"] == "incomplete_candidate_search":
            text = f"{left} 与 {right} 的所选键已按全量核验，宽表候选搜索仍有未检查的字段组合。请核实业务键。"
        elif review["reason"] == "competing_reachable_keys":
            text = f"{left} 与 {right} 的候选键在本次上游实际引用的记录中给出了不同归属。请核实业务键。"
        elif review["reason"] == "incomplete_reachable_search":
            text = f"{left} 与 {right} 在上游引用的记录中仍有未检查的候选键。请核实业务键。"
        elif review["reason"] == "unverified_identifier_scope":
            text = f"{left} 与 {right} 的编号落在同一紧密数值范围。请核实两边编号是否由同一业务体系分配。"
        elif review["reason"] == "conflicting_identifier_meanings":
            text = f"{left} 与 {right} 的登记字段含义不同。请核实它们是否引用同一标识体系。"
        elif missing_scope:
            text = f"{left} 与 {right} 的当前关联少了改变结果的业务限制。请核实包含分区或有效期的关联定义。"
        elif selected.get("definition", {}).get("method") == "effective":
            text = f"{left} 与 {right} 应采用哪个事件时点和生效区间？请说明业务依据。"
        questions.append({"id": "join_" + digest(review["id"])[:18], "kind": "association", "text": text,
                          "options": [evidence[key] for key in (review["id"], *review["alternatives"])],
                          **({"disallowed_options": [review["id"]]} if missing_scope else {})})
    model_questions = list(dict.fromkeys(run.get("model_proposal", {}).get("questions", [])))
    questions.extend({"id": "model_" + digest(text)[:18], "kind": "model", "text": text, "options": []}
                     for text in model_questions)
    join_issues = {f"关联 {review.get('label', review['id'])} 需要业务确认（{review['reason']}）。"
                   for review in run.get("join_review", [])}
    join_issues.update(f"关联 {review['id']} 需要业务键确认（{review['reason']}）。"
                       for review in run.get("join_review", []))
    remaining = dict.fromkeys(issue for issue in run.get("issues", []) if issue not in join_issues and issue not in model_questions)
    questions.extend({"id": "check_" + digest(issue)[:18], "kind": "validation", "text": issue, "options": []}
                     for issue in remaining)
    return questions


def checked_answers(request: ClarificationRequest, run: dict) -> list[dict]:
    questions = {question["id"]: question for question in questions_for(run)}
    if len({answer.question_id for answer in request.answers}) != len(request.answers):
        raise ValueError("同一个问题在一轮中只能回答一次。")
    answers = []
    for answer in request.answers:
        question = questions.get(answer.question_id)
        if question is None:
            raise ValueError("问题已发生变化，请刷新后再回答。")
        options = {candidate["id"]: candidate for candidate in question["options"]}
        if answer.candidate is not None and answer.candidate not in options:
            raise ValueError("请为关联问题选择列出的候选键。")
        if answer.candidate in question.get("disallowed_options", ()):
            raise ValueError("当前关联缺少影响结果的限制，请选择带业务约束的候选。")
        answers.append({"question_id": answer.question_id, "question": question["text"], "answer": answer.answer,
                        "candidate": options.get(answer.candidate)})
    return answers
