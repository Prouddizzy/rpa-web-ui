from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..models import Project


HEADERS = ["项目名称", "公司名", "联系人", "部门", "岗位", "负责内容", "手机", "座机", "微信", "邮箱", "公司地址", "其他地址", "项目URL", "项目状态"]


def export_contacts(session: Session, output: Path) -> Path:
    projects = session.scalars(select(Project).options(selectinload(Project.contacts)).order_by(Project.id)).all()
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "联系人信息"
    sheet.append(HEADERS)
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1769AA")
    for project in projects:
        if not project.contacts:
            sheet.append([project.name, "", "", "", "", "", "", "", "", "", "", "", project.url or "", project.status])
            continue
        for contact in project.contacts:
            sheet.append([
                project.name,
                contact.organization or "",
                contact.name,
                contact.department or "",
                contact.role or "",
                contact.responsibility or "",
                contact.phone,
                contact.landline or "",
                contact.wechat or "",
                contact.email or "",
                contact.company_address or contact.address or "",
                contact.address or "",
                project.url or "",
                project.status,
            ])
    widths = [54, 32, 14, 18, 18, 28, 18, 18, 20, 28, 48, 48, 70, 16]
    for index, width in enumerate(widths, 1):
        sheet.column_dimensions[chr(64 + index)].width = width
    sheet.freeze_panes = "A2"
    output.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(output)
    return output
