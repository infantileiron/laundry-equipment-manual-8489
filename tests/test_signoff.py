import copy
import random
import unittest

from app.domain import signoff
from app.domain.contracts import DEMOS, POLICY, RECORDS
from app.domain.engine import evaluate
from tests.support import CatalogCase, VIEWER


def rows_without(*ids):
    return copy.deepcopy([row for row in RECORDS if row["id"] not in ids])


def day_page(number, signer="日用品领用员", effective="2026-10-02", withdrawn=False):
    return {"id": f"OLD-{number}", "kind": "signature_page", "branch": "滨河", "number": number,
            "purpose": "日用", "signer": signer, "effective": effective, "page": 7,
            "withdrawn": withdrawn, "operators": ["demo-viewer", "river-lead"]}


def group_page(number, signer="团单保管员", effective="2026-09-03", withdrawn=False):
    return {"id": f"OLD-{number}", "kind": "signature_page", "branch": "滨河", "number": number,
            "purpose": "团单", "signer": signer, "effective": effective, "page": 2,
            "withdrawn": withdrawn, "operators": ["demo-viewer", "river-lead"]}


def renumber(source, target, purpose, effective):
    return {"id": f"RN-{source}-{target}", "kind": "renumber", "branch": "滨河", "from": source,
            "to": target, "purpose": purpose, "effective": effective,
            "operators": ["demo-viewer", "river-lead"]}


class SlipSignoff(unittest.TestCase):
    def ask(self, text, rows=None, **extra):
        return evaluate({"branch": "滨河", "text": text, **extra}, RECORDS if rows is None else rows, POLICY, {})

    def test_renumbered_twice_reaches_current_page(self):
        result = self.ask("旧补领单 L-07 是日用，该找谁签收")
        self.assertEqual(result["items"][0]["id"], "CL-H-SIGN-DAY")
        self.assertEqual(result["items"][0]["signer"], "班次领用员")
        self.assertEqual([step["to"] for step in result["items"][0]["chain"]], ["L-11", "L-19"])

    def test_split_branches_with_different_signers_ask_for_purpose(self):
        result = self.ask("旧补领单 L-07 该找谁签收")
        self.assertEqual(result["items"], [])
        self.assertEqual(result["abstention"], "clarify_purpose")
        self.assertEqual({option["purpose"] for option in result["clarification"]["options"]}, {"日用", "团单"})
        signers = {option["signer"] for option in result["clarification"]["options"]}
        self.assertEqual(len(signers), 2)

    def test_purpose_argument_disambiguates_split(self):
        self.assertEqual(self.ask("旧补领单 L-07", purpose="团单")["items"][0]["signer"], "团单保管员")
        self.assertEqual(self.ask("旧补领单 L-07", purpose="日用")["items"][0]["signer"], "班次领用员")

    def test_split_branches_with_same_signer_do_not_ask(self):
        rows = [
            {"id": "SLIP", "kind": "slip", "branch": "滨河", "number": "L-07", "operators": ["demo-viewer"]},
            renumber("L-07", "A-1", "日用", "2026-10-01"),
            renumber("L-07", "B-1", "团单", "2026-10-01"),
            {"id": "PA", "kind": "signature_page", "branch": "滨河", "number": "A-1", "purpose": "日用",
             "signer": "同一人", "operators": ["demo-viewer"]},
            {"id": "PB", "kind": "signature_page", "branch": "滨河", "number": "B-1", "purpose": "团单",
             "signer": "同一人", "operators": ["demo-viewer"]},
        ]
        result = self.ask("旧补领单 L-07 该找谁签收", rows)
        self.assertIsNone(result["abstention"])
        self.assertEqual({item["signer"] for item in result["items"]}, {"同一人"})

    def test_daily_new_page_arrived_group_missing_does_not_block_daily(self):
        rows = rows_without("CL-H-SIGN-GROUP")
        rows.append(group_page("L-07"))
        self.assertEqual(self.ask("旧补领单 L-07 日用该找谁签收", rows)["items"][0]["id"], "CL-H-SIGN-DAY")
        group = self.ask("旧补领单 L-07 团单该找谁签收", rows)
        self.assertEqual(group["items"][0]["version"], "old")
        self.assertIn("旧版", group["items"][0]["note"])
        self.assertIn("G-21", group["items"][0]["note"])

    def test_group_new_page_arrived_daily_missing_does_not_block_group(self):
        rows = rows_without("CL-H-SIGN-DAY")
        rows.append(day_page("L-11"))
        self.assertEqual(self.ask("旧补领单 L-07 团单该找谁签收", rows)["items"][0]["id"], "CL-H-SIGN-GROUP")
        daily = self.ask("旧补领单 L-07 日用该找谁签收", rows)
        self.assertEqual((daily["items"][0]["version"], daily["items"][0]["number"]), ("old", "L-11"))

    def test_withdrawn_old_page_requires_on_site_check(self):
        rows = rows_without("CL-H-SIGN-DAY")
        rows.append(day_page("L-11", withdrawn=True))
        result = self.ask("旧补领单 L-07 日用该找谁签收", rows)
        self.assertEqual(result["items"], [])
        self.assertEqual(result["abstention"], "verify_onsite")
        self.assertEqual(result["verification"]["reason"], "old_page_withdrawn")

    def test_withdrawn_current_page_requires_on_site_check(self):
        rows = copy.deepcopy(RECORDS)
        for row in rows:
            if row["id"] == "CL-H-SIGN-DAY":
                row["withdrawn"] = True
        result = self.ask("旧补领单 L-07 日用该找谁签收", rows)
        self.assertEqual(result["abstention"], "verify_onsite")
        self.assertEqual(result["verification"]["reason"], "current_page_withdrawn")

    def test_print_resume_loop_back_to_old_number_requires_check(self):
        rows = copy.deepcopy(RECORDS)
        rows.append(renumber("L-19", "L-07", "日用", "2026-11-10"))
        result = self.ask("旧补领单 L-07 日用该找谁签收", rows)
        self.assertEqual(result["items"], [])
        self.assertEqual(result["abstention"], "verify_onsite")
        self.assertEqual(result["verification"]["reason"], "returns_to_original_number")
        self.assertIn("现场核对", result["verification"]["message"])

    def test_arrival_order_does_not_change_resolution(self):
        rows = copy.deepcopy(RECORDS)
        random.Random(11).shuffle(rows)
        self.assertEqual(self.ask("旧补领单 L-07 日用该找谁签收", rows)["items"][0]["id"], "CL-H-SIGN-DAY")
        # A later-dated renumber wins even when it arrives first.
        rows = rows_without() + [
            renumber("L-11", "L-25", "日用", "2026-11-20"),
            {"id": "CL-H-SIGN-DAY2", "kind": "signature_page", "branch": "滨河", "number": "L-25",
             "purpose": "日用", "signer": "当班组长", "effective": "2026-11-20",
             "operators": ["demo-viewer", "river-lead"]},
        ]
        result = self.ask("旧补领单 L-07 日用该找谁签收", rows)
        self.assertEqual(result["items"][0]["signer"], "当班组长")

    def test_other_branch_and_other_operator_cannot_read(self):
        result = evaluate({"branch": "塔东", "text": "旧补领单 L-07 日用该找谁签收"}, RECORDS, POLICY, {})
        self.assertEqual(result["abstention"], "access_or_evidence_unavailable")
        self.assertEqual(result["items"], [])


class SlipSignoffCatalog(CatalogCase):
    def test_demo_covers_signoff_case(self):
        self.seed()
        report = self.catalog.demo()
        self.assertEqual(report["passed"], len(DEMOS))
        query, expected = next(case for case in DEMOS if case[1] == "CL-H-SIGN-DAY")
        self.assertEqual(self.catalog.search(VIEWER, query)["items"][0]["id"], expected)

    def test_signoff_result_is_addressed_by_release(self):
        self.seed()
        result = self.catalog.search(VIEWER, {"branch": "滨河", "text": "旧补领单 L-07 日用该找谁签收"})
        self.assertEqual(result["items"][0]["id"], "CL-H-SIGN-DAY")
        self.assertEqual(result["generation"], 1)
        self.assertEqual(signoff.PURPOSES, ("日用", "团单"))
