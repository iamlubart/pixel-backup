"""Команда iOS «Почистити iPhone після бекапу»: бере список з Mac і видаляє лише те, що вже в Google Фото.
Файл збирається під адресу цього Mac у домашній мережі і підписується `shortcuts sign` (лише macOS)."""
import os
import plistlib
import subprocess
import uuid


def build(url, dest):
    """url — адреса списку (…/api/iphone/cleanup.txt); dest — куди покласти підписаний .shortcut. True, якщо вийшло."""
    URL = url
    U=lambda: str(uuid.uuid4()).upper()
    url_uuid, find_uuid, fmt_uuid, txt_uuid, match_uuid = U(), U(), U(), U(), U()
    g_if1, g_rep, g_if2 = U(), U(), U()
    def out(uid, name): return {"Type": "ActionOutput", "OutputUUID": uid, "OutputName": name}
    def att(v): return {"Value": v, "WFSerializationType": "WFTextTokenAttachment"}
    def tok(parts):
        s = ""; rng = {}
        for p in parts:
            if isinstance(p, str): s += p
            else: rng[f"{{{len(s)}, 1}}"] = p; s += "\ufffc"
        return {"Value": {"string": s, "attachmentsByRange": rng}, "WFSerializationType": "WFTextTokenString"}
    repitem = {"Type": "Variable", "VariableName": "Repeat Item"}
    def prop(v, name): return dict(v, Aggrandizements=[{"Type": "WFPropertyVariableAggrandizement", "PropertyName": name}])
    A = []
    def act(i, **p): A.append({"WFWorkflowActionIdentifier": i, "WFWorkflowActionParameters": p})
    datefmt = {"Type": "WFDateFormatVariableAggrandizement", "WFDateFormatStyle": "Custom", "WFDateFormat": "yyyyMMddHHmmss"}
    def cdate(v): return dict(v, Aggrandizements=[{"Type": "WFPropertyVariableAggrandizement", "PropertyName": "Creation Date"}, datefmt])
    cnt_uuid, cntp_uuid, rep_uuid, g_if3 = U(), U(), U(), U()
    inp = {"Type": "ExtensionInput"}
    q = lambda part="": URL + "?q=auto" + (f"&part={part}" if part else "")   # що саме чистити, пам'ятає Mac (кнопка на сторінці)
    s_uuid, e_uuid, sd_uuid, ed_uuid, nx_uuid, g_if4 = U(), U(), U(), U(), U(), U()
    act("is.workflow.actions.downloadurl", UUID=url_uuid, WFURL=q())
    act("is.workflow.actions.conditional", GroupingIdentifier=g_if1, WFControlFlowMode=0, WFCondition=100,
        WFInput={"Type": "Variable", "Variable": att(out(url_uuid, "Contents of URL"))})
    # межі порції за датою зйомки — щоб перебирати ~400 фото, а не всю бібліотеку
    act("is.workflow.actions.downloadurl", UUID=s_uuid, WFURL=q("start"))
    act("is.workflow.actions.detect.date", UUID=sd_uuid, WFInput=att(out(s_uuid, "Contents of URL")))
    act("is.workflow.actions.downloadurl", UUID=e_uuid, WFURL=q("end"))
    act("is.workflow.actions.detect.date", UUID=ed_uuid, WFInput=att(out(e_uuid, "Contents of URL")))
    act("is.workflow.actions.filter.photos", UUID=find_uuid, WFContentItemFilter={
        "Value": {"WFActionParameterFilterPrefix": 1, "WFContentPredicateBoundedDate": False,
                  "WFActionParameterFilterTemplates": [{
                      "Operator": 1003, "Property": "Date Taken", "Removable": True,
                      "Values": {"Unit": 4, "Date": att(out(sd_uuid, "Dates")), "AnotherDate": att(out(ed_uuid, "Dates"))},
                      "VariableOverrides": {"dateValue": att(out(sd_uuid, "Dates")), "anotherDateValue": att(out(ed_uuid, "Dates"))}}]},
        "WFSerializationType": "WFContentPredicateTableTemplate"})
    act("is.workflow.actions.repeat.each", GroupingIdentifier=g_rep, WFControlFlowMode=0, UUID=rep_uuid,
        WFInput=att(out(find_uuid, "Photos")))
    act("is.workflow.actions.format.date", UUID=fmt_uuid, WFDateFormatStyle="Custom", WFDateFormat="yyyyMMddHHmmss",
        WFDate=tok([prop(repitem, "Creation Date")]))
    act("is.workflow.actions.gettext", UUID=txt_uuid, WFTextActionText=tok(["K:", prop(repitem, "Name"), "#", out(fmt_uuid, "Formatted Date"), "#"]))
    mt_uuid = U()
    act("is.workflow.actions.text.match", UUID=mt_uuid, WFMatchTextCaseSensitive=False,
        text=tok([out(url_uuid, "Contents of URL")]), WFMatchTextPattern=tok([out(txt_uuid, "Text")]))
    act("is.workflow.actions.conditional", GroupingIdentifier=g_if2, WFControlFlowMode=0, WFCondition=100,
        WFInput={"Type": "Variable", "Variable": att(out(mt_uuid, "Matches"))})
    act("is.workflow.actions.getvariable", WFVariable=att(repitem))
    act("is.workflow.actions.conditional", GroupingIdentifier=g_if2, WFControlFlowMode=2)
    act("is.workflow.actions.repeat.each", GroupingIdentifier=g_rep, WFControlFlowMode=2, UUID=rep_uuid)
    # без звіту на Mac: iOS вважає будь-які дані про фото «надсиланням фото» і блокує Команду
    act("is.workflow.actions.conditional", GroupingIdentifier=g_if3, WFControlFlowMode=0, WFCondition=100,
        WFInput={"Type": "Variable", "Variable": att(out(rep_uuid, "Repeat Results"))})
    act("is.workflow.actions.deletephotos", photos=att(out(rep_uuid, "Repeat Results")))
    act("is.workflow.actions.conditional", GroupingIdentifier=g_if3, WFControlFlowMode=2)
    # наступна порція — новим запуском цієї ж Команди
    act("is.workflow.actions.downloadurl", UUID=nx_uuid, WFURL=q("next"))
    act("is.workflow.actions.conditional", GroupingIdentifier=g_if4, WFControlFlowMode=0, WFCondition=100,
        WFInput={"Type": "Variable", "Variable": att(out(nx_uuid, "Contents of URL"))})
    act("is.workflow.actions.openurl", WFInput=tok(["shortcuts://run-shortcut?name=%D0%9E%D1%87%D0%B8%D1%81%D1%82%D0%B8%D1%82%D0%B8%20iPhone"]))
    act("is.workflow.actions.conditional", GroupingIdentifier=g_if4, WFControlFlowMode=2)
    act("is.workflow.actions.conditional", GroupingIdentifier=g_if1, WFControlFlowMode=2)
    wf = {"WFWorkflowActions": A, "WFWorkflowClientVersion": "2605.0.5", "WFWorkflowMinimumClientVersion": 900,
          "WFWorkflowMinimumClientVersionString": "900", "WFWorkflowName": "Очистити iPhone",
          "WFWorkflowIcon": {"WFWorkflowIconStartColor": 4282601983, "WFWorkflowIconGlyphNumber": 59511},
          "WFWorkflowImportQuestions": [], "WFWorkflowInputContentItemClasses": ["WFStringContentItem"], "WFWorkflowOutputContentItemClasses": [],
          "WFWorkflowTypes": [], "WFWorkflowHasShortcutInputVariables": True}
    raw = os.path.splitext(dest)[0] + "-unsigned.shortcut"
    plistlib.dump(wf, open(raw, "wb"), fmt=plistlib.FMT_BINARY)
    try:
        r = subprocess.run(["shortcuts", "sign", "-i", raw, "-o", dest, "--mode", "anyone"],
                           capture_output=True, text=True, timeout=120)
        return r.returncode == 0 and os.path.exists(dest)
    except Exception:
        return False
    finally:
        try:
            os.remove(raw)
        except OSError:
            pass
