from __future__ import annotations

import unittest

from kydw.domain import FilterDefinition, is_valid_phone, normalize_phone, normalize_project_name
from kydw.models import Contact
from kydw.state_machine import ensure_project_transition
from kydw.workflow import clean_project_title, contact_completion, is_quota_message, parse_contact_dialog, parse_contacts_from_text


class DomainTests(unittest.TestCase):
    def test_filter_signature_is_stable(self) -> None:
        self.assertEqual(FilterDefinition().signature(), FilterDefinition().signature())

    def test_project_name_normalization_removes_display_version(self) -> None:
        self.assertEqual(normalize_project_name(" 项目 A v2 "), "项目a")
        self.assertEqual(normalize_project_name("项目A v1"), normalize_project_name("项目A v2"))
        self.assertEqual(clean_project_title("河北某医药项目 V1"), "河北某医药项目")

    def test_phone_validation(self) -> None:
        self.assertEqual(normalize_phone("138 0013 8000"), "13800138000")
        self.assertTrue(is_valid_phone("010-12345678"))
        self.assertFalse(is_valid_phone("123"))

    def test_parse_multiple_contacts(self) -> None:
        text = "联系人：张经理\n手机：13800138000\n联系人：李工\n电话：010-12345678"
        result = parse_contacts_from_text(text)
        self.assertEqual({row["name"] for row in result}, {"张经理", "李工"})

    def test_parse_contact_dialog_with_card_context(self) -> None:
        result = parse_contact_dialog(
            "联系人：吕先生\n手机号：15712347366",
            {"organization": "河北八亿时空药业有限公司", "role": "项目部"},
        )
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result["name"], "吕先生")
        self.assertEqual(result["phone"], "15712347366")
        self.assertEqual(result["organization"], "河北八亿时空药业有限公司")

    def test_parse_contact_dialog_accepts_grouped_mobile_number(self) -> None:
        result = parse_contact_dialog("联系人电话\n\n联系人：吕海波\n\n手机号：157 3378 7366\n\n关闭")
        self.assertIsNotNone(result)
        assert result is not None
        self.assertEqual(result["name"], "吕海波")
        self.assertEqual(result["phone"], "15733787366")

    def test_quota_message_detection(self) -> None:
        self.assertTrue(is_quota_message("今日查看次数已达上限，请联系您的专属顾问"))
        self.assertFalse(is_quota_message("联系人电话：13800138000"))

    def test_project_contact_completion_supports_partial_success(self) -> None:
        cards = [
            {"card_index": 0, "name": "张**", "phone": "138****8000", "masked": True, "organization": "甲公司"},
            {"card_index": 1, "name": "李**", "phone": "139****9000", "masked": True, "organization": "乙设计院"},
        ]
        first = Contact(project_id=1, name="张三", phone="13800138000", raw_json='{"card_index":"0","masked_phone":"138****8000"}')
        second = Contact(project_id=1, name="李四", phone="13900139000", raw_json='{"card_index":"1","masked_phone":"139****9000"}')
        partial = contact_completion(cards, [first])
        complete = contact_completion(cards, [first, second])
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["resolved_contacts"], 1)
        self.assertEqual(complete["status"], "completed")

    def test_state_machine_rejects_invalid_transition(self) -> None:
        with self.assertRaises(ValueError):
            ensure_project_transition("completed", "failed")


if __name__ == "__main__":
    unittest.main()
