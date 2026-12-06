import re
from hashlib import sha256
import json
import unicodedata

from .signoff import resolve as resolve_signoff


PHRASES = {"集毛盒": "绒屑盒", "洗衣液": "洗涤剂", "滤网": "过滤网"}
FOLLOWUPS = ("该页", "这一步", "上面", "那里", "该处", "这一项")
SIGNOFF_WORDS = ("补领", "签收", "找谁", "谁签", "签收人")
SLIP_NUMBER = re.compile(r"[A-Za-z]{1,4}-[A-Za-z0-9]+")
ASCII = re.compile(r"[a-z0-9]{2,}")
CJK = re.compile(r"[\u3400-\u9fff]+")


def bounded(value, label, maximum):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError(f"{label}长度须为 1–{maximum} 字")
    return value.strip()


def principal(context):
    return bounded(context.get("actor", "demo-viewer"), "操作人", 100)


def normalize(text):
    output = unicodedata.normalize("NFKC", text).casefold()
    for raw, normalized in PHRASES.items():
        output = output.replace(raw, normalized)
    return output


def terms(text):
    text = normalize(text)
    tokens = set(ASCII.findall(text))
    for segment in CJK.findall(text):
        tokens.update(segment[index:index + 2] for index in range(len(segment) - 1))
    return tokens


def _authorized(manual, actor, branch):
    return manual.get("kind") == "manual" and not manual.get("withdrawn") and (
        manual["branch"] == branch and actor in manual["operators"]
    )


def visible_manuals(records, actor, branch):
    return {row["id"]: row for row in records if _authorized(row, actor, branch)}


def manual_snapshot(visible, context):
    documents = [visible[key] for key in sorted(visible)]
    material = json.dumps(documents, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return [context.get("revision", 0), sha256(material.encode()).hexdigest()]


def _citation(manual, score, matched):
    return {
        "id": manual["id"], "title": manual["title"], "section": manual["section"],
        "page": manual["page"], "edition": manual["edition"],
        "text": manual["text"], "score": score, "matched_terms": sorted(matched),
    }


def _reply(reason, items=None):
    return {"items": items or [], "abstention": reason}


def _followup(query, records, visible, branch, actor, context):
    cursor = query.get("previous_turn")
    if cursor is None:
        return None, None
    cursor = bounded(cursor, "对话承接标识", 100)
    reference = next((row for row in records if row["id"] == cursor and row.get("kind") == "turn"), None)
    if not reference or reference["actor"] != actor or reference["branch"] != branch:
        return None, "unavailable_previous_turn"
    if reference["snapshot"] != manual_snapshot(visible, context) or reference["manual"] not in visible:
        return None, "stale_previous_turn"
    return reference, None


def _signoff_request(query, text):
    explicit = query.get("slip")
    if explicit is not None:
        return explicit, query.get("purpose")
    matches = SLIP_NUMBER.findall(query.get("text", ""))
    slip = max(matches, key=len) if matches else None
    if slip is None:
        return None
    purpose = query.get("purpose")
    if purpose is None:
        # A purpose stated in the question ("日用的 L-07") counts as written;
        # otherwise leave it unset so split branches can ask for clarification.
        for marker in ("日用", "团单"):
            if marker in text:
                purpose = marker
                break
    if purpose is not None or any(word in text for word in SIGNOFF_WORDS):
        return slip, purpose
    return None


def _signoff_answer(query, records, branch, actor, slip, purpose):
    answer = resolve_signoff(records, branch, actor, slip, purpose)
    if (not answer.get("items") and answer.get("abstention") == "access_or_evidence_unavailable"
            and not answer.get("verification") and not answer.get("clarification")):
        return None
    result = {"items": answer.get("items", []), "abstention": answer.get("abstention")}
    for key in ("verification", "clarification", "purpose", "purposes", "signers"):
        if key in answer:
            result[key] = answer[key]
    return result


def evaluate(query, records, policy, context):
    branch = bounded(query.get("branch"), "直营网点", 50)
    text = normalize(bounded(query.get("text"), "问题", 300))
    actor = principal(context)
    cutoff = policy.get("cutoff")
    if type(cutoff) is not int or not 1 <= cutoff <= 20 or type(policy.get("enabled")) is not bool:
        raise ValueError("手册检索策略配置无效")
    if not policy["enabled"]:
        return _reply("retrieval_disabled")
    if branch not in policy["principals"].get(actor, ()):
        return _reply("access_or_evidence_unavailable")
    slip = _signoff_request(query, text)
    if slip is not None:
        answer = _signoff_answer(query, records, branch, actor, *slip)
        if answer is not None:
            return answer
    visible = visible_manuals(records, actor, branch)
    previous, invalid = _followup(query, records, visible, branch, actor, context)
    if invalid:
        return _reply(invalid)
    opening = query.get("previous_turn") is not None and any(marker in text for marker in FOLLOWUPS)
    query_terms = terms(text)
    ranked = []
    for row in visible.values():
        tag_matches = {tag for tag in row["tags"] if normalize(tag) in text}
        evidence = query_terms.intersection(terms(row["section"] + " " + row["text"]))
        score = 3 * len(tag_matches) + min(len(evidence), 6)
        if opening and previous and previous["manual"] == row["id"]:
            score += max(cutoff, 4)
        if score >= cutoff:
            ranked.append((-score, row["id"], _citation(row, score, tag_matches)))
    if not ranked:
        return _reply("access_or_evidence_unavailable")
    ordered = [item for _, _, item in sorted(ranked)[:3]]
    return _reply(None, ordered)
