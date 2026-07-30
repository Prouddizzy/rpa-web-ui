from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from openpyxl import load_workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..domain import is_valid_phone, normalize_phone, normalize_project_name
from ..models import Contact, Project


@dataclass(slots=True)
class ImportReport:
    rows_seen: int = 0
    projects_created: int = 0
    contacts_created: int = 0
    duplicates_skipped: int = 0
    invalid_rows: int = 0
    suspicious_company_values: int = 0


ALIASES = {
    "project": "项目名称",
    "company": "公司名",
    "contact": "联系人",
    "role": "岗位",
    "responsibility": "负责内容",
    "phone": "手机",
    "landline": "座机",
    "wechat": "微信",
    "address": "地址",
    "url": "项目URL",
}


def import_legacy_excel(session: Session, path: Path) -> ImportReport:
    if not path.exists():
        raise FileNotFoundError(path)
    report = ImportReport()
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = workbook["联系人信息"] if "联系人信息" in workbook.sheetnames else workbook.active
        rows = sheet.iter_rows(values_only=True)
        header = [str(value).strip() if value is not None else "" for value in next(rows)]
        positions = {name: header.index(column) for name, column in ALIASES.items() if column in header}
        required = {"project", "contact", "phone"}
        missing = required - positions.keys()
        if missing:
            raise ValueError(f"Excel 缺少核心列: {sorted(missing)}")

        for row in rows:
            if not any(value not in (None, "") for value in row):
                continue
            report.rows_seen += 1
            project_name = _cell(row, positions.get("project"))
            contact_name = _cell(row, positions.get("contact"))
            phone = normalize_phone(_cell(row, positions.get("phone")))
            landline = normalize_phone(_cell(row, positions.get("landline")))
            primary_phone = phone if is_valid_phone(phone) else landline
            if not project_name or not contact_name or not is_valid_phone(primary_phone):
                report.invalid_rows += 1
                continue

            normalized_name = normalize_project_name(project_name)
            project = session.scalar(select(Project).where(Project.normalized_name == normalized_name))
            if project is None:
                url = _cell(row, positions.get("url")) or None
                project = Project(
                    name=project_name,
                    normalized_name=normalized_name,
                    url=url,
                    status="completed",
                    core_complete=True,
                    source="legacy_excel",
                )
                session.add(project)
                session.flush()
                report.projects_created += 1
            else:
                project.core_complete = True
                project.status = "completed"

            duplicate = session.scalar(
                select(Contact).where(
                    Contact.project_id == project.id,
                    Contact.name == contact_name,
                    Contact.phone == primary_phone,
                )
            )
            if duplicate:
                report.duplicates_skipped += 1
                continue

            company = _cell(row, positions.get("company")) or None
            if company == "会员中心":
                company = None
                report.suspicious_company_values += 1
            contact = Contact(
                project_id=project.id,
                organization=company,
                name=contact_name,
                role=_cell(row, positions.get("role")) or None,
                responsibility=_cell(row, positions.get("responsibility")) or None,
                phone=primary_phone,
                landline=landline or None,
                wechat=_cell(row, positions.get("wechat")) or None,
                address=_cell(row, positions.get("address")) or None,
            )
            session.add(contact)
            report.contacts_created += 1
    finally:
        workbook.close()
    session.flush()
    return report


def _cell(row: tuple, index: int | None) -> str:
    if index is None or index >= len(row) or row[index] is None:
        return ""
    return str(row[index]).strip()
