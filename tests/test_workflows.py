"""Replay the repair workflows through the conversation and storage interfaces."""
from concurrent.futures import ThreadPoolExecutor

from backend.domain import Store
from backend.conversation import ChatLog
from tests.support import RepairCase, create, lookup, roster, scripted, tomorrow, update


class WorkflowTests(RepairCase):
    def setUp(self):
        super().setUp()
        self.log = ChatLog(self.path)
        self.seq = 0

    def say(self, text, *steps):
        self.seq += 1
        with scripted(*steps):
            return self.log.respond(self.store, text, str(self.seq))

    def ticket(self, reply):
        return next(c['result']['ticket'] for c in reversed(reply['trace']) if c['result'].get('ticket'))

    def test_self_check_without_visit_or_touching_an_old_ticket(self):
        before = self.store.dashboard('resident')['tickets']
        first = self.say('客厅空调不制冷', lookup("devices"), lookup("manuals", model="HT-A01"), "是否处于送风模式？")
        self.assertIn('送风', first['reply'])
        self.assertEqual([c['args']['kind'] for c in first['trace']], ['devices', 'manuals'])
        self.assertIn('自助排查结束', self.say('切回制冷，现在正常了', "自助排查结束。")['reply'])
        self.assertEqual(self.store.dashboard('resident')['tickets'], before)

    def test_two_symptoms_backup_and_warranty_expiry(self):
        self.store.set_duty('manager', 'W02', False)
        first = self.say('空调不制冷还滴水，赶紧来修', "水是否靠近带电设备？")
        self.assertIn('带电设备', first['reply'])
        ticket = self.ticket(self.say('卧室，水没靠近插座，已经试过制冷，还是滴水，正常使用，明天下午两点可以上门', roster("hvac"), create("空调不制冷还滴水，赶紧来修。卧室，水没靠近插座，已经试过制冷，还是滴水，正常使用，明天下午两点可以上门", "hvac", location="B栋403 卧室", worker_id="W04", slot=tomorrow())))
        self.assertEqual((ticket['worker_id'], ticket['assessment']['rule']), ('W04', 'F02'))
        self.assertIn('首选', ticket['assessment']['dispatch'])
        self.assertIn('M-AC-03', ticket['assessment']['manuals'])
        self.assertIn('还是滴水', ticket['assessment']['facts'])
        self.assertEqual(ticket['assessment']['asset']['room'], 'B栋403')

    def test_reversal_stops_dispatch_until_second_confirmation(self):
        ticket = self.ticket(self.say('客厅空调正常使用，持续滴水，附近没有电器，请报修，明天下午两点可以上门', roster('hvac'), create('客厅空调正常使用，持续滴水', 'hvac', worker_id='W02', slot=tomorrow())))
        tid, slot = ticket['id'], ticket['slot']
        self.assertEqual(ticket['assessment']['rule'], 'F01')
        changed = self.ticket(self.say('刚才那单补充，是我自己改装了排水管才漏水的', update("append", tid)))
        self.assertEqual((changed['id'],changed['worker_id'],changed['slot']), (tid,'',''))
        self.assertEqual(changed['actions'], ['accept_fee'])
        self.assertIn('80 元',self.say(tid+' 费用由谁承担？', lookup('tickets', ticket_id=tid), '需要确认模拟费用 80 元。')['reply'])
        retry = dict(action='reschedule', ticket_id=tid, worker_id='W02', slot=slot)
        self.assertEqual(self.store.execute('update_ticket', retry)['code'],'fee_required')
        self.assertFalse(self.store.action('manager',tid,'accept_fee')['ok'])
        self.assertTrue(self.store.action('resident',tid,'accept_fee')['ok'])
        self.assertEqual(self.store.execute('update_ticket', retry)['ticket']['status'],'assigned')
        reopened_store = Store(self.path)
        reread = reopened_store.execute('lookup_records', {'kind':'tickets','ticket_id':tid})['records'][0]
        self.assertEqual(reread['assessment']['fee_state'],'accepted')
        self.assertTrue(any('二次确认' in e['text'] for e in reread['events']))

    def test_uncertain_damage_and_separate_room_histories(self):
        other = self.store.for_room('B栋402')
        message = '卧室空调可能是我撞坏了，附近没有电器，请登记给管家'
        with scripted(create(message, 'hvac', location='B栋402 卧室')):
            first = self.log.respond(other, message, 'same')
        ticket = self.ticket(first)
        self.assertEqual(ticket['assessment']['rule'], 'F04')
        self.assertEqual(ticket['assessment']['asset']['model'],'HT-A02')
        self.assertEqual(self.log.messages(room='B栋403'), [])
        self.assertTrue(self.log.messages(room='B栋402'))
        self.assertFalse(self.store.execute('lookup_records', {'kind':'tickets','ticket_id':ticket['id']})['records'])
        self.assertEqual(len(other.dashboard('resident')['rooms']),6)
        self.assertTrue(all(d['room']=='B栋402' for d in other.room_devices()))

    def test_fee_dispute_can_be_reviewed_by_manager(self):
        initial = self.store.execute('create_ticket',dict(title='空调故障',category='hvac',
                                      description='客厅空调是我撞坏的'))['ticket']
        tid = initial['id']
        reply = self.store.execute('update_ticket',dict(action='append',ticket_id=tid,note='更正，不是我撞坏的，费用有异议'))
        self.assertEqual(reply['ticket']['assessment']['fee_state'],'disputed')
        extra = dict(action="append", ticket_id=tid, note="补充：平时正常使用。")
        self.assertEqual(self.store.execute("update_ticket", extra)["ticket"]["assessment"]["fee_state"], "disputed")
        self.assertFalse(self.store.action('resident',tid,'waive_fee')['ok'])
        self.assertEqual(self.store.action('manager',tid,'waive_fee')['ticket']['assessment']['fee_state'],'waived')
        reread = self.store.execute("update_ticket", {**extra, "note": "另补充：平时都正常使用。"})
        self.assertEqual(reread["ticket"]["assessment"]["fee_state"], "waived")

    def test_no_available_technician_preserves_request_without_a_visit(self):
        for worker in ("W02","W04"):
            self.store.set_duty("manager", worker, False)
        result = self.ticket(self.say("客厅空调正常使用，滴水，附近没有电器，请报修，明天下午两点可以上门", roster("hvac"), create("客厅空调滴水", "hvac", schedule_note="没有可用的同技能师傅。")))
        self.assertEqual((result["worker_id"], result["slot"], result["status"]), ("", "", "pending"))
        self.assertIn("没有可用", result["assessment"]["dispatch"])

    def test_room_scoped_write_receipts_with_same_request_id(self):
        args = dict(title="设备异响",description="柜门松动")
        other = self.store.for_room("B栋401")
        one = self.store.execute("create_ticket",args,"one")["ticket"]
        two = other.execute("create_ticket",args,"one")["ticket"]
        self.assertNotEqual(one["id"],two["id"])
        self.assertEqual(other.execute("lookup_records",dict(kind="tickets",request_id="one"))["records"][0]["id"],two["id"])

    def test_location_supplement_identifies_equipment(self):
        created = self.store.execute("create_ticket", {
            "title": "空调滴水", "category": "hvac", "description": "空调正常使用，持续滴水",
        })["ticket"]
        self.assertIsNone(created["assessment"]["asset"])
        updated = self.store.execute("update_ticket", {
            "action": "append", "ticket_id": created["id"], "note": "补充位置，在卧室。",
        })["ticket"]["assessment"]
        self.assertEqual(updated["asset"]["area"], "卧室")
        self.assertIn("M-AC-03", updated["manuals"])
        self.assertIn("持续滴水", updated["facts"])

    def test_concurrent_retry_survives_reopen(self):
        message = "夜间天花板有摩擦声，请登记给管家处理"
        count = len(self.store.dashboard("resident")["tickets"])
        with scripted(create(message)), ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.log.respond(self.store, message, "same-click"), range(2)))
        self.assertEqual(results[0], results[1])
        self.assertEqual(len(self.store.dashboard("resident")["tickets"]), count + 1)
        self.assertEqual(len(ChatLog(self.path).messages()), 2)
        with self.assertRaises(ValueError):
            self.log.respond(self.store, "另一个报修", "same-click")
