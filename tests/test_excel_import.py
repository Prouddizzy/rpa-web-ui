from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from kydw.db import Base
from kydw.models import Contact, Project
from kydw.services.excel_import import import_legacy_excel


class ExcelImportTests(unittest.TestCase):
    def test_import_is_idempotent_and_filters_bad_company(self) -> None:
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "contacts.xlsx"
            workbook = Workbook()
            sheet = workbook.active
            sheet.title = "联系人信息"
            sheet.append(["项目名称", "公司名", "联系人", "岗位", "负责内容", "手机", "座机", "微信", "地址", "项目URL"])
            sheet.append(["测试项目v1", "会员中心", "张经理", "采购", "采购", "13800138000", "", "", "北京", ""])
            sheet.append(["测试项目v1", "会员中心", "张经理", "采购", "采购", "13800138000", "", "", "北京", ""])
            workbook.save(path)
            with Session(engine) as session:
                report = import_legacy_excel(session, path)
                session.commit()
                self.assertEqual(report.projects_created, 1)
                self.assertEqual(report.contacts_created, 1)
                self.assertEqual(report.duplicates_skipped, 1)
                self.assertEqual(session.scalar(select(func.count(Project.id))), 1)
                self.assertEqual(session.scalar(select(func.count(Contact.id))), 1)
                contact = session.scalar(select(Contact))
                self.assertIsNone(contact.organization)


if __name__ == "__main__":
    unittest.main()

