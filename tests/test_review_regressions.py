"""Business boundary regressions found in the final project review."""
from backend import assessment, booking, domain, permissions
from backend.receipts import ground_reply
from tests.support import DialogCase, create, roster, tomorrow


class ReviewRegressions(DialogCase):
    def test_present_danger_wording_differs_from_hypotheses_and_ignition(self):
        for text in ("插座打火怎么办？", "插座在冒火星", "厨房燃气泄漏", "有天然气味", "房间着火了！"):
            with self.subTest(text=text):
                self.assertTrue(permissions.reported_danger(text))
        for text in ("如果插座打火怎么办？", "并没有燃气泄漏", "没闻到天然气味", "闻不到明显的燃气味",
                     "没闻到异味或者煤气味", "炉子没着火",
                     "灶具点着火后松手就灭", "我们的打火打不着", "会不会冒火星？"):
            with self.subTest(text=text):
                self.assertFalse(permissions.reported_danger(text))

    def test_rephrased_create_proposals_reuse_the_first_ticket(self):
        first = create("卧室窗框松动")["tool_calls"][0]
        second = create("窗户维修，重新提交")["tool_calls"][0]
        second["id"] = "alternate"
        count = len(self.store.dashboard("resident")["tickets"])
        reply = self.say("卧室窗框松动关不上了，请登记给管家，先别上门。",
                         {"tool_calls": [first, second]}, "已登记。")
        writes = [call["result"] for call in reply["trace"] if call["tool"] == "create_ticket"]
        self.assertEqual(len(writes), 2)
        self.assertEqual(writes[0]["ticket"]["id"], writes[1]["ticket"]["id"])
        self.assertTrue(writes[1]["reused"])
        self.assertEqual(len(self.store.dashboard("resident")["tickets"]), count + 1)

    def test_water_at_an_outlet_in_a_named_room_escalates_only_the_original(self):
        self.store = self.store.for_room("B栋402")
        start = self.say("厨房水槽接口滴水，水都在盆里，没有靠近插座。请登记给管家，先不要上门。",
                         create("厨房水槽接口滴水", "plumbing"))
        original = start["trace"][-1]["result"]["ticket"]
        phrase = "刚才那单的水已经流到厨房的插座旁边了。我已远离，先不要上门。"
        result = self.say(phrase)
        urgent = result["trace"][-1]["result"]["ticket"]
        self.assertEqual((urgent["id"], urgent["status"], urgent["slot"]), (original["id"], "urgent", ""))
        self.assertEqual(urgent["constraints"], original["constraints"])
        self.assertIn(phrase, urgent["assessment"]["facts"])
        for text in ("水没有流到客厅的插座旁。", "水不靠近厨房插座。", "如果水流到卧室的插排怎么办？"):
            self.assertFalse(permissions.reported_danger(text), text)

    def test_unusable_appliance_has_no_assumed_wear_or_fee_assignment(self):
        result = self.say("客厅空调无法正常使用。屏幕显示 E1，一开机就自动关机。请登记给管家，先别上门。",
                          create("客厅空调故障", "hvac"))
        record = result["trace"][-1]["result"]["ticket"]["assessment"]
        self.assertEqual((record["rule"], record["asset"]["id"], record["manuals"]),
                         ("F04", "D-403-01", ["M-AC-02"]))
        self.assertTrue(assessment.confirmed_wear("一直在正常使用，已经用久了"))

    def test_dashboard_error_code_preserves_proven_asset_and_no_unknown_guide(self):
        facts = "客厅 HT-A01 空调面板显示 E-01，一开机就自动关机。"
        record = assessment.assess(self.store.fixture, self.store.room_devices(), facts,
                                   "B栋403 客厅", domain.now().date().isoformat())
        self.assertEqual((record["equipment_status"], record["asset"]["model"]), ("matched", "HT-A01"))
        self.assertNotIn("M-AC-02", record["manuals"])
        self.assertIn("E-01", record["facts"])

    def test_one_parser_respects_exact_dates_windows_and_alternatives(self):
        slots = [tomorrow(hour) for hour in (9, 13, 14, 16, 19)]
        cases = {
            "明天下午两点之前": [13],
            "明天下午两点到四点": [14, 16],
            "明天上午九点或晚上七点": [9, 19],
            "明天上午九点以后": [9],
            "明天25:00": [],
            "明天9:2": [],
        }
        for text, hours in cases.items():
            with self.subTest(text=text):
                self.assertEqual(booking.time_filter(text, slots), [tomorrow(hour) for hour in hours])
        self.assertEqual(booking.time_filter("明天下午两点", ["坏:时段"]), [])

    def test_model_cannot_book_requested_cutoff_as_a_slot(self):
        started = len(self.store.dashboard("resident")["tickets"])
        result = self.say("卧室空调遥控器换了电池还是没反应，请报修。明天下午两点之前可以上门。",
                          roster("hvac"), create("空调遥控器坏了", "hvac", worker_id="W02", slot=tomorrow()),
                          create("空调遥控器换了电池还是没反应", "hvac"))
        self.assertTrue(any(call["result"].get("code") == "permission_required" for call in result["trace"]))
        saved = self.store.dashboard("resident")["tickets"]
        self.assertEqual(len(saved), started + 1)
        self.assertEqual((saved[0]["status"], saved[0]["worker_id"], saved[0]["slot"]), ("pending", "", ""))

    def test_writing_in_progress_language_requires_a_receipt(self):
        self.assertIn("未查到成功办理", ground_reply([], "正在登记险情，请稍候。"))
        question = "已记下。要我登记吗？"
        self.assertEqual(ground_reply([], question), question)
