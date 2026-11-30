from datetime import timedelta
import json
from unittest.mock import patch

from backend import completion
from backend.llm import ProviderError
from backend.domain import DomainError, now
from tests.support import RepairCase


class CompletionTest(RepairCase):
    ticket_id = "R-1001"
    report = "接口密封垫老化，已更换，放水复测没有渗漏。"

    def issue(self, ticket_id=None, worker_id="W01", name=""):
        return self.store.action("manager", ticket_id or self.ticket_id, "share_completion",
                                 worker_id, name)["link"]["token"]

    def begin_repair(self):
        result = self.store.action("manager", self.ticket_id, "record_accept", "W01")
        self.assertTrue(result["ok"])

    def test_technician_reports_and_manager_can_decide_after_tenant_closes(self):
        self.begin_repair()
        token = self.issue()
        preview = self.store.completion_report(token)
        self.assertEqual(set(preview), {"ticket_id", "technician", "submitted"})
        self.assertFalse(preview["submitted"])
        original = next(t for t in self.store.dashboard("resident")["tickets"] if t["id"] == self.ticket_id)
        self.store.completion_report(token, submit=True, description=self.report)
        self.store.completion_report(token, submit=True, description=self.report)
        with self.assertRaises(DomainError) as rejected:
            self.store.completion_report(token, submit=True, description="另一份描述")
        self.assertEqual(rejected.exception.code, "already_submitted")

        ticket = self.store.action("resident", self.ticket_id, "confirm")["ticket"]
        self.assertEqual(ticket["status"], "closed")
        [record] = ticket["repair_reports"]
        self.assertEqual(record["description"], self.report)
        self.assertEqual(record["stage"], "pending")
        with patch("backend.completion.llm.complete", side_effect=ProviderError("test")):
            self.assertTrue(self.store.assess_next_completion())
        self.assertFalse(self.store.assess_next_completion())
        args = {"party": "landlord", "report_id": record["id"], "note": "密封部件自然老化。"}
        for role in ("worker", "resident"):
            self.assertFalse(self.store.action(role, self.ticket_id, "set_responsibility", **args)["ok"])
        decision = self.store.action("manager", self.ticket_id, "set_responsibility", **args)["ticket"]
        self.assertEqual(decision["repair_reports"][0]["responsibility"], "房东 100%")
        self.assertEqual(decision["repair_reports"][0]["basis"], args["note"])
        self.assertEqual(decision["assessment"], original["assessment"])
        another_view = self.store.for_room("B栋402").dashboard("resident")
        self.assertNotIn(self.ticket_id, {t["id"] for t in another_view["tickets"]})

    def test_regeneration_expiry_and_legacy_completion_revoke_pending_link(self):
        self.begin_repair()
        stale = self.issue()
        token = self.issue()
        with self.assertRaises(DomainError):
            self.store.completion_report(stale)
        with patch("backend.domain.now", return_value=now() + timedelta(days=3)):
            with self.assertRaises(DomainError):
                self.store.completion_report(token, submit=True, description=self.report)
        completed = self.store.action("manager", self.ticket_id, "record_complete", "W01")["ticket"]
        self.assertEqual(completed["status"], "review")
        self.assertNotIn("repair_reports", completed)
        with self.assertRaises(DomainError):
            self.store.completion_report(token, submit=True, description=self.report)

    def test_manager_can_invite_external_technician_and_keep_history_on_return(self):
        result = self.store.execute("create_ticket", {"title": "柜门松动", "description": "卧室衣柜门合页松动"})
        ticket_id = result["ticket"]["id"]
        self.store.action("manager", ticket_id, "take")
        self.assertFalse(self.store.action("manager", ticket_id, "share_completion", "")["ok"])
        token = self.issue(ticket_id, "", "林师傅")
        self.assertEqual(self.store.completion_report(token)["technician"], "林师傅")
        with self.assertRaises(DomainError):
            self.store.completion_report(token, submit=True, description=" ")
        self.store.completion_report(token, submit=True, description="更换合页，开合正常。")
        ticket = self.store.action("resident", ticket_id, "reopen", note="下侧合页仍有松动。")["ticket"]
        self.assertEqual(ticket["status"], "pending")
        self.assertEqual(ticket["repair_reports"][0]["description"], "更换合页，开合正常。")

    def shared_case(self, shares=None):
        tenant_quote = "我不小心撞坏柜门"
        on_site = "柜门新撞裂，合页也有旧锈损，已更换。"
        ticket = self.store.execute("create_ticket", {
            "title": "柜门损坏",
            "description": tenant_quote + "，交付时房东配套衣柜的合页就松动了。"
        })["ticket"]
        tid = ticket["id"]
        if ticket["assessment"]["fee_state"] == "awaiting":
            self.store.action("resident", tid, "accept_fee")
        self.assertTrue(self.store.action("manager", tid, "take")["ok"])
        token = self.issue(tid, "", "林师傅")
        self.store.completion_report(token, submit=True, description=on_site)
        recommendation = {
            "shares": {"resident": 60, "landlord": 40} if shares is None else shares,
            "basis": "租客承认撞击，现场同时证实原有合页锈损。",
            "resident_quote": tenant_quote, "technician_quote": on_site
        }
        with patch("backend.completion.llm.complete", return_value={"content": json.dumps(recommendation)}) as model:
            self.assertTrue(self.store.assess_next_completion())
        source = json.loads(model.call_args.args[0][1]["content"])
        self.assertIn(tenant_quote, source["resident"])
        self.assertEqual(source["technician"], on_site)
        acted = self.store.execute("lookup_records", {"kind": "tickets", "ticket_id": tid})["records"][0]
        return tid, token, acted["repair_reports"][0]

    def test_agent_can_propose_percentages_and_both_parties_confirm(self):
        tid, token, evidence = self.shared_case()
        self.assertEqual(evidence["agent"]["shares"], {"resident": 60, "landlord": 40})
        self.assertEqual(evidence["stage"], "awaiting")
        blocked = self.store.action("manager", tid, "set_responsibility", report_id=evidence["id"],
                                    shares={"landlord": 100}, note="未转管家")
        self.assertEqual(blocked["code"], "action_unavailable")
        response = self.store.action("resident", tid, "responsibility_response", report_id=evidence["id"], choice="accepted")
        self.assertTrue(response["ok"])
        worker = self.store.completion_report(token, response={"choice": "accepted"})["verdict"]
        self.assertNotIn("resident_quote", worker["agent"])
        self.assertEqual(worker["stage"], "confirmed")

    def test_either_party_can_escalate_and_manager_can_replace_split(self):
        tid, token, evidence = self.shared_case()
        note = "租客认为旧铰链的损坏影响更大。"
        disputed = self.store.action("resident", tid, "responsibility_response",
                                     report_id=evidence["id"], choice="disputed", note=note)
        self.assertEqual(disputed["ticket"]["repair_reports"][0]["stage"], "review")
        worker = self.store.completion_report(token, response={"choice": "disputed", "note": "冲击仅作用于门板。"})
        self.assertEqual(worker["verdict"]["stage"], "review")
        bad = self.store.action("manager", tid, "set_responsibility", report_id=evidence["id"],
                                shares={"resident": 40, "landlord": 55}, note="总计无效")
        self.assertEqual(bad["code"], "invalid_field")
        decided = self.store.action("manager", tid, "set_responsibility", report_id=evidence["id"],
                                    shares={"resident": 40, "landlord": 60}, note="复核后调整双方比例。")
        latest = decided["ticket"]["repair_reports"][0]
        self.assertEqual(latest["stage"], "resolved")
        self.assertEqual(latest["agent"]["shares"], {"resident": 60, "landlord": 40})
        self.assertEqual(latest["shares"], {"resident": 40, "landlord": 60})
        self.assertEqual(latest["responses"]["resident"]["note"], note)
        self.assertEqual(self.store.completion_report(token)["verdict"]["stage"], "resolved")

    def test_technician_can_initiate_review_and_invalid_model_split_is_escalated(self):
        _, token, _ = self.shared_case()
        self.assertEqual(self.store.completion_report(token, response={
            "choice": "disputed", "note": "还需查验门板撞痕的形成时间。"
        })["verdict"]["stage"], "review")
        _, _, evidence = self.shared_case(shares={"resident": 60, "landlord": 50})
        self.assertEqual((evidence["stage"], evidence["agent"]["shares"]), ("review", {}))

    def test_an_excerpt_of_a_denial_cannot_support_a_resident_share(self):
        model = {"shares": {"resident": 60, "landlord": 40}, "basis": "有撞痕。",
                 "resident_quote": "我撞坏的", "technician_quote": "门板有撞痕"}
        with patch("backend.completion.llm.complete", return_value={"content": json.dumps(model)}):
            verdict = completion.recommend("不是我撞坏的。", "门板有撞痕。", "房东配套")
        self.assertEqual(verdict["shares"], {})
