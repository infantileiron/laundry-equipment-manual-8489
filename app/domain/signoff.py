"""Trace an old replenishment slip to the current signature page.

The foreman may carry a slip whose number has been renumbered, possibly twice.  A
number can also split into separate daily-use (日用) and group-order (团单)
branches with different signers.  Renumber records and signature pages reach the
store out of order, so this module never trusts arrival order: every ordering
decision uses the record's effective date (with the record ID as a deterministic
tie-breaker).

Resolution rules:

* Follow the renumber chain for the slip's purpose to the latest number.
* If the purpose is absent and the two branches lead to different signers (or
  one branch cannot be resolved), ask the caller to confirm the purpose.
* Resolve each purpose independently: a new daily-use page must not be held back
  because the group-order page has not arrived yet.
* A still-usable page for a superseded number is returned and marked as the old
  version.
* A withdrawn page, a missing page, or a chain that loops back to the original
  number (a printing interruption followed by a resumed print) requires an
  on-site check instead of naming a signer.
"""

PURPOSES = ("日用", "团单")
ALIASES = {
    "日用": "日用", "日常": "日用", "日常用": "日用", "daily": "日用",
    "团单": "团单", "团体": "团单", "团体单": "团单", "团队单": "团单", "group": "团单",
}
CHAIN_LIMIT = 25


def canonical_purpose(value):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("补领单用途须为文字")
    text = value.strip()
    if not text:
        return None
    return ALIASES.get(text.casefold(), text)


def _stamp(record):
    """Effective ordering key, independent of the order records arrived in."""
    for key in ("effective", "issued", "date"):
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, int) and not isinstance(value, bool):
            return str(value)
    return ""


def _order(record):
    return (_stamp(record), str(record.get("id", "")), str(record.get("to", "")),
            str(record.get("number", "")), str(record.get("signer", "")))


def _allowed(record, actor):
    operators = record.get("operators")
    return operators is None or (isinstance(operators, (list, tuple)) and actor in operators)


def _visible(records, branch, actor, kind, include_withdrawn=False):
    rows = []
    for row in records:
        if not isinstance(row, dict) or row.get("kind") != kind:
            continue
        if row.get("branch") != branch:
            continue
        if not include_withdrawn and row.get("withdrawn"):
            continue
        if _allowed(row, actor):
            rows.append(row)
    return rows


def _purpose_of(record):
    try:
        return canonical_purpose(record.get("purpose"))
    except ValueError:
        return None


def _page_numbers(page):
    numbers = page.get("number")
    if isinstance(numbers, str):
        value = [numbers]
    elif isinstance(numbers, list):
        value = [item for item in numbers if isinstance(item, str)]
    else:
        value = []
    extra = page.get("numbers")
    if isinstance(extra, list):
        value.extend(item for item in extra if isinstance(item, str))
    return [item.strip() for item in value if item.strip()]


def _next_numbers(renumbers, purpose):
    """Map a number to every renumber record that applies to it for ``purpose``."""
    mapping = {}
    for row in renumbers:
        source, target = row.get("from"), row.get("to")
        if not isinstance(source, str) or not isinstance(target, str):
            continue
        if not source.strip() or not target.strip():
            continue
        applies = _purpose_of(row)
        if applies not in (None, purpose):
            continue
        mapping.setdefault(source.strip(), []).append(row)
    return mapping


def trace(start, purpose, renumbers):
    """Follow the latest renumber for each number; detect cycles and resets."""
    mapping = _next_numbers(renumbers, purpose)
    visited = {start}
    order = [start]
    steps = []
    current = start
    while True:
        candidates = mapping.get(current)
        if not candidates:
            return {"final": current, "steps": steps, "numbers": order,
                    "loop": None, "reason": None}
        chosen = max(candidates, key=_order)
        target = chosen["to"].strip()
        steps.append({"id": chosen.get("id"), "from": current, "to": target,
                      "purpose": _purpose_of(chosen), "effective": _stamp(chosen)})
        if target in visited:
            reason = "returns_to_original_number" if target == start else "renumber_cycle"
            return {"final": current, "steps": steps, "numbers": order,
                    "loop": target, "reason": reason}
        if len(steps) >= CHAIN_LIMIT:
            return {"final": target, "steps": steps, "numbers": order + [target],
                    "loop": None, "reason": "renumber_chain_too_long"}
        visited.add(target)
        order.append(target)
        current = target


def _page_for(pages, purpose, numbers):
    candidates = [page for page in pages
                  if _purpose_of(page) == purpose and any(number in numbers for number in _page_numbers(page))]
    return sorted(candidates, key=_order)


def _verification(reason, branch, slip, purpose, trace_result, message):
    return {
        "reason": reason,
        "message": message,
        "branch": branch,
        "slip": slip,
        "purpose": purpose,
        "number": trace_result["final"],
        "chain": trace_result["steps"],
    }


def _item(page, page_number, version, note, branch, slip, purpose, trace_result):
    return {
        "id": page.get("id"),
        "title": page.get("title", "补领单签收页"),
        "section": page.get("section", "补领单签收"),
        "page": page.get("page"),
        "edition": page.get("edition"),
        "text": page.get("text", ""),
        "score": 1,
        "matched_terms": [],
        "signer": page.get("signer"),
        "number": page_number,
        "target_number": trace_result["final"],
        "purpose": purpose,
        "version": version,
        "note": note,
        "branch": branch,
        "slip": slip,
        "chain": trace_result["steps"],
    }


def _resolve_one(records, branch, slip, purpose, renumbers, pages):
    trace_result = trace(slip, purpose, renumbers)
    steps = trace_result["steps"]
    chain_note = "；".join(f"{step['from']}→{step['to']}" for step in steps)

    if trace_result["reason"] == "returns_to_original_number":
        return {"status": "verify", "verification": _verification(
            "returns_to_original_number", branch, slip, purpose, trace_result,
            f"印发中断后恢复后号段绕回旧号（{chain_note}），请现场核对签收页后再交付。")}
    if trace_result["reason"] == "renumber_cycle":
        return {"status": "verify", "verification": _verification(
            "renumber_cycle", branch, slip, purpose, trace_result,
            f"换号记录形成回路（{chain_note}），无法确定现行签收页，请现场核对。")}
    if trace_result["reason"] == "renumber_chain_too_long":
        return {"status": "verify", "verification": _verification(
            "renumber_chain_too_long", branch, slip, purpose, trace_result,
            "换号记录过多，无法可靠确认现行签收页，请现场核对。")}

    final = trace_result["final"]
    final_pages = _page_for(pages, purpose, [final])
    active_final = [page for page in final_pages if not page.get("withdrawn")]
    if active_final:
        page = active_final[-1]
        note = f"现行签收页（{final}）" + (f"；换号：{chain_note}" if steps else "")
        return {"status": "current", "item": _item(page, final, "current", note, branch, slip, purpose, trace_result)}
    if final_pages:
        return {"status": "verify", "verification": _verification(
            "current_page_withdrawn", branch, slip, purpose, trace_result,
            f"现行签收页（{final}）已撤回，请现场核对签收人，以免送错人。")}

    # The page for the newest number has not arrived yet.  A page for an older
    # number in the chain can still be used, but it must be labelled as old.
    earlier = [number for number in trace_result["numbers"] if number != final]
    earlier_pages = _page_for(pages, purpose, earlier)
    active_earlier = [page for page in earlier_pages if not page.get("withdrawn")]
    if active_earlier:
        page = active_earlier[-1]
        page_number = next(number for number in reversed(earlier) if number in _page_numbers(page))
        note = f"旧版签收页（{page_number}，{final} 的新页尚未到店），如已印发新页请以新页为准"
        return {"status": "old", "item": _item(page, page_number, "old", note, branch, slip, purpose, trace_result)}
    if earlier_pages:
        return {"status": "verify", "verification": _verification(
            "old_page_withdrawn", branch, slip, purpose, trace_result,
            "可用的旧签收页已撤回，新页又未到店，请现场核对签收人，以免送错人。")}
    return {"status": "verify", "verification": _verification(
        "no_signature_page", branch, slip, purpose, trace_result,
        "未找到对应的现行或旧版签收页，请现场核对。")}


def _slip_purpose(records, branch, actor, slip):
    slips = _visible(records, branch, actor, "slip")
    matches = [row for row in slips if isinstance(row.get("number"), str)
               and row["number"].strip() == slip]
    for row in sorted(matches, key=_order, reverse=True):
        purpose = _purpose_of(row)
        if purpose is not None:
            return purpose
    return None


def _candidate_purposes(records, branch, actor, slip, requested):
    if requested is not None:
        return [requested]
    renumbers = _visible(records, branch, actor, "renumber")
    pages = _visible(records, branch, actor, "signature_page", include_withdrawn=True)
    found = set()
    for row in renumbers + pages:
        purpose = _purpose_of(row)
        if purpose is not None:
            found.add(purpose)
    candidates = []
    for purpose in sorted(found):
        trace_result = trace(slip, purpose, renumbers)
        start_pages = _page_for(pages, purpose, [slip])
        if trace_result["steps"] or start_pages:
            candidates.append(purpose)
    return candidates


def _option(result):
    if result["status"] in ("current", "old"):
        item = result["item"]
        return {"purpose": item["purpose"], "status": result["status"], "signer": item["signer"],
                "page": item["id"], "number": item["number"], "version": item["version"],
                "note": item["note"]}
    verification = result["verification"]
    return {"purpose": verification["purpose"], "status": "verify", "signer": None,
            "page": None, "number": verification["number"],
            "note": verification["message"], "reason": verification["reason"]}


def resolve(records, branch, actor, slip, purpose=None):
    """Resolve ``slip`` for ``actor`` at ``branch``.

    Returns a search-shaped result: ``items`` plus either ``abstention`` or a
    ``clarification`` / ``verification`` block.  Existing manual items are
    excluded because only signoff records are consulted here.
    """
    if not isinstance(slip, str) or not slip.strip() or len(slip) > 80:
        raise ValueError("补领单号须为 1–80 字")
    slip = slip.strip()
    requested = canonical_purpose(purpose)
    if requested is None:
        requested = _slip_purpose(records, branch, actor, slip)

    renumbers = _visible(records, branch, actor, "renumber")
    pages = _visible(records, branch, actor, "signature_page", include_withdrawn=True)
    if requested is None:
        candidates = _candidate_purposes(records, branch, actor, slip, None)
        if not candidates:
            return {"items": [], "abstention": "access_or_evidence_unavailable",
                    "branch": branch, "slip": slip}
    else:
        candidates = [requested]

    results = {purpose_name: _resolve_one(records, branch, slip, purpose_name, renumbers, pages)
               for purpose_name in candidates}

    if len(candidates) == 1:
        result = results[candidates[0]]
        if result["status"] in ("current", "old"):
            return {"items": [result["item"]], "abstention": None,
                    "branch": branch, "slip": slip, "purpose": candidates[0]}
        return {"items": [], "abstention": "verify_onsite",
                "verification": result["verification"],
                "branch": branch, "slip": slip, "purpose": candidates[0]}

    # Purpose was omitted.  Ask only when the branches cannot be shown to name
    # the same signer; otherwise every usable page may be returned as-is.
    if all(result["status"] in ("current", "old") for result in results.values()):
        signers = {result["item"]["signer"] for result in results.values()}
        if len(signers) == 1:
            return {"items": [results[name]["item"] for name in candidates],
                    "abstention": None, "branch": branch, "slip": slip,
                    "signers": sorted(str(signer) for signer in signers)}
    else:
        statuses = {result["status"] for result in results.values()}
        if statuses == {"verify"}:
            reasons = {result["verification"]["reason"] for result in results.values()}
            if len(reasons) == 1:
                return {"items": [], "abstention": "verify_onsite",
                        "verification": results[candidates[0]]["verification"],
                        "branch": branch, "slip": slip, "purposes": candidates}
    options = [_option(results[name]) for name in candidates]
    return {
        "items": [],
        "abstention": "clarify_purpose",
        "clarification": {
            "question": "补领单未写用途，日用与团单的签收人不同，请先确认用途再查签收页。",
            "options": options,
            "pending": [name for name in candidates if results[name]["status"] == "verify"],
        },
        "branch": branch, "slip": slip, "purposes": candidates,
    }


# Aliases kept for callers that use a shorter name.
resolve_signoff = resolve
