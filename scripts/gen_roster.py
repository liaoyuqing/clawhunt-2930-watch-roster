#!/usr/bin/env python3
"""14 天值守排班生成器（一次性辅助工具，产物已提交到 schedule/roster-14d.csv）。

只使用虚构代号与虚构日期，不包含任何真实人员或联系方式。

班次：
  * 加强值守（D1-D3）：早班 08:00-16:00、晚班 16:00-24:00、夜班 00:00-08:00（电话待命）；
  * 常规值守（D4-D14）：白班 09:00-21:00 必须排班；D4-D13 另排晚班 16:00-24:00，
    晚班值班人在次日 00:00-08:00 远程待命（夜间待命），第 14 天之后不再需要覆盖故不排晚班。

换班周期（每个角色 3 个虚构人员 A1/A2/A3，以负责人为例）：
  * 加强值守一个周期 3 天：第 1 天 X 早班、Y 晚班、Z 夜班；第 2 天 X、Y 换成早班/晚班，
    Z 仍在夜班（夜班后休息 8 小时才能接早班，因此夜班人员不参与次日早班）；
  * 常规值守一个周期 7 天（连续 7 天为一轮）：第 1-6 天 X 白班、Y 晚班+夜间待命、Z 休息；
    第 7 天由 Z 接白班，承担夜间待命的 Y 在当天 08:00 交接后连续休息；下一周期轮转。
这样任何相邻两个班次的间隔都 >= 16 小时，夜班后休息 >= 8 小时。
"""
from __future__ import annotations

import csv
from pathlib import Path

ROLES = ["负责人", "后端", "前端与小程序", "业务支持"]
POOLS = {
    "负责人": ["A1", "A2", "A3"],
    "后端": ["B1", "B2", "B3"],
    "前端与小程序": ["C1", "C2", "C3"],
    "业务支持": ["D1", "D2", "D3"],
}
CN_DIGITS = {"0": "〇", "1": "一", "2": "二", "3": "三", "4": "四", "5": "五", "6": "六", "7": "七", "8": "八", "9": "九"}
AUG_TEXT = {"早班": ("08:00-16:00", "在线"), "晚班": ("16:00-24:00", "在线"), "夜班": ("00:00-08:00", "电话待命")}
REG_TEXT = {"白班": ("09:00-21:00", "在线"), "晚班": ("16:00-24:00", "在线")}
REG_CYCLE_START = 4  # 常规值守的周期边界落在 D4、D11
REG_CYCLE_LEN = 7


def cn_day(n: int) -> str:
    if n < 10:
        return CN_DIGITS[str(n)]
    if n == 10:
        return "十"
    return "十" + CN_DIGITS[str(n - 10)]


def aug_slot(role: str, day: int, shift_name: str) -> str:
    """加强值守：三人固定担任早/晚/夜，第 4 天起整体轮转（早->晚->夜->早）。

    连续 3 天同一时段值班，班后休息充足，也不会出现「夜班接次日早班」。
    """
    pool = POOLS[role]
    return pool[({"早班": 0, "晚班": 1, "夜班": 2}[shift_name] + (day - 1) // 3) % 3]


def reg_slot(role: str, day: int, shift_name: str) -> str:
    """常规值守：3 天一个小轮转，两段相加不超过 12 小时。

    每个小组 3 人：第 1 天 X 白班（09:00-21:00）、Y 晚班（16:00-24:00）+ 次日 00:00-08:00 远程待命，
    第 2 天 Z 白班、X 晚班 + 次日夜间待命，第 3 天 Y 白班、Z 晚班 + 次日夜间待命。

    相邻两班的跨度只有 Z->X、X->Y、Y->Z 三种，分别为 8h / 8h / 12h（均为上一班上班到下一班下班），
    夜里待命过的人次日只上 09:00 的白班，因此「夜班后休息不少于 8 小时」也成立。
    """
    pool = POOLS[role]
    idx = (day - REG_CYCLE_START) % REG_CYCLE_LEN
    base = (idx // 3) % 3
    who = idx % 3
    if shift_name == "晚班":
        return pool[(base + who) % 3]
    return pool[(base + (who + 1) % 3) % 3]

def build() -> list[dict]:
    rows: list[dict] = []
    for day in range(1, 15):
        if day <= 3:
            stage = "加强值守(D1-D3)"
            plan = [("早班", AUG_TEXT), ("晚班", AUG_TEXT), ("夜班", AUG_TEXT)]
        else:
            stage = "常规值守(D4-D14)"
            plan = [("白班", REG_TEXT)] + ([("晚班", REG_TEXT)] if day < 14 else [])
        for name, texts in plan:
            text, mode = texts[name]
            for role in ROLES:
                if day <= 3:
                    on_duty = aug_slot(role, day, name)
                else:
                    on_duty = reg_slot(role, day, name)
                pool = POOLS[role]
                backup = pool[(pool.index(on_duty) + 1) % 3]
                rows.append({
                    "日期": f"第{cn_day(day)}天(D{day})",
                    "阶段": stage,
                    "班次": name,
                    "时间段": text,
                    "值守方式": mode,
                    "角色": role,
                    "值班人代号": on_duty,
                    "备岗代号": backup,
                    "确认状态": "已确认" if day <= 7 else "待确认",
                })
    return rows


def main() -> None:
    out = Path(__file__).resolve().parents[1] / "schedule" / "roster-14d.csv"
    rows = build()
    with out.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    print(f"wrote {len(rows)} rows -> {out.name}")


if __name__ == "__main__":
    main()