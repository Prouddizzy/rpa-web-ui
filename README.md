# 科易多闻采集工作台

本项目使用 Microsoft Edge + Playwright 采集已获授权的科易多闻会员工程信息。SQLite 是任务、断点、联系人和失败记录的唯一事实来源，Excel 仅用于导入旧数据和导出结果。

## 已实现

- 默认筛选任务：医药 / 化学原料药及制剂 / 最后一个版本 / 5000 万以上 / 原料--反应。
- 配置化页面节点与节点健康记录。
- 筛选条件读取、严格比较、设置后复核和解密前安全门。
- 项目及联系人去重、旧 Excel 清洗导入。
- Edge 持久化会话、人工验证码登录。
- 项目级断点、两次尝试、错误分类、截图和脱敏 HTML 快照。
- 每次运行解密次数上限及网站额度耗尽识别。
- 人工单条或多选顺序重试；系统不自动选择失败项目。
- Vue 3 + Element Plus 管理界面和 FastAPI 后端。

## 完整采集循环

工作台目前提供 19 个可独立执行、标记正确/错误和备注的校准节点。正式任务按以下闭环运行：

1. 打开首页检测专用 Edge 登录态，通过会员首页顶部 Tab 进入工程信息。
2. 读取现有筛选；不匹配时只选择“医药 > 化学原料药及制剂”，再设置版本、金额和工艺路线并复核。
3. 每页先读取约 15 个项目名称，与 SQLite 中已有项目和核心联系人比对；完整项目不打开详情、不消耗额度。
4. 打开待采项目后，一次性提取项目名称、URL、全部单位，以及每个单位下的脱敏联系人、电话、岗位、职责、微信、座机和地址；程序视角按单位分组显示。
5. 以上一步固定的联系人清单为准，逐个点击“联系TA”，将完整姓名和电话写回对应联系人并立即增量入库。
6. 关闭详情并继续本页；本页完成后自动下一页。暂停、登录过期、网站额度到限均保存页码和项目状态。
7. 次日人工点击“从断点继续”时，只有跨自然日的额度暂停任务才会重置当次解锁计数；同日禁止绕过额度保护。

## 首次运行

1. 编辑 `.env`，填写 `KEYSCOOPS_USERNAME` 和 `KEYSCOOPS_PASSWORD`。
2. 初始化数据库：

   ```powershell
   $env:PYTHONPATH = "src"
   python -m kydw.cli init-db
   ```

3. 旧 Excel 已导入；如需重新导入可执行：

   ```powershell
   python -m kydw.cli import-excel "C:\path\contacts.xlsx"
   ```

4. 启动控制台：

   ```powershell
   .\start.ps1
   ```

5. 浏览器访问 `http://127.0.0.1:8787`。局域网电脑使用运行主机的局域网 IP 和端口 `8787`。

## 安全开关

`.env` 中 `KYDW_ALLOW_REVEAL=true` 时，“补全并保存全部联系人”校准节点会按当前项目联系人清单顺序点击“联系TA”；`KYDW_REVEAL_LIMIT_PER_RUN=3` 控制正式任务单次联调最多消耗次数。

筛选条件无法唯一确认、节点失效或登录过期时任务会停止，不会继续点击联系方式按钮。

## 常用命令

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
python -m kydw.cli login
python -m kydw.cli probe
python -m kydw.cli run
python -m kydw.cli retry 12 31 44
```
