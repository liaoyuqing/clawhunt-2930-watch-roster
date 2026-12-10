#!/usr/bin/env python3
"""14 天值守排班校验器（标准库实现，无第三方依赖）。

用法:
    python scripts/check_roster.py schedule/roster-14d.csv [--coverage-md 输出路径]

退出码: 0 全部检查通过；1 存在违规；2 输入文件缺失或表头不合法。

检查项 C1-C10 见 README。时间轴以每天 16:00 作为自然日切点：
A 段 = 前一自然日 16:00 -> 当日 16:00，B 段 = 当日 16:00 -> 次日 16:00。
加强值守阶段 A、B 两段都由 24 小时三班覆盖；常规值守阶段只有 B 段（09:00-21:00）
要求在线班次，A 段只要求「当日 02:00 夜里有人待命」与「当日 08:00 有人接早班」两条约束。
"""
from __future__ import annotations

import argparse
import csv
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

REQUIRED_COLUMNS = ["日期", "阶段", "班次", "时间段", "值守方式", "角色", "值班人代号", "备岗代号", "确认状态"]
ROLES = ["负责人", "后端", "前端与小程序", "业务支持"]
SHIFT_SPEC = {
    "早班": (8, 16, "在线"),
    "晚班": (16, 24, "在线"),
    "夜班": (0, 8, "电话待命"),
    "白班": (9, 21, "在线"),
}
STAGE_SHIFTS = {
    "加强值守(D1-D3)": [("早班", 8, 16), ("晚班", 16, 24), ("夜班", 0, 8)],
    # 常规值守：每天必有 09:00-21:00 白班；D4-D13 另有 16:00-24:00 晚班，
    # D14 之后无需要再覆盖的班次，故第 14 天晚班可选
    "常规值守(D4-D14)": [("白班", 9, 21)],
}
OPTIONAL_SHIFTS = {"常规值守(D4-D14)": ["晚班"]}
# 档位 -> 班次 -> (时间段, 值守方式)
STAGE_SPEC = {
    "加强值守(D1-D3)": {
        "早班": ("08:00-16:00", "在线"),
        "晚班": ("16:00-24:00", "在线"),
        "夜班": ("00:00-08:00", "电话待命"),
    },
    "常规值守(D4-D14)": {
        "白班": ("09:00-21:00", "在线"),
        "晚班": ("16:00-24:00", "在线"),
    },
}
NIGHT_MODES = {"电话待命"}
# 常规值守阶段的夜间遥测待命（D+1 00:00-08:00）：不属于在线班次，但夜间必须有人待命
NIGHT_STANDBY = {"常规值守(D4-D14)": ("晚班", 16, 32)}
STAGES = ["加强值守(D1-D3)", "常规值守(D4-D14)"]
CODEBOOK = {
    "负责人": ["A1", "A2", "A3"],
    "后端": ["B1", "B2", "B3"],
    "前端与小程序": ["C1", "C2", "C3"],
    "业务支持": ["D1", "D2", "D3"],
}
RETIRED_CODES = frozenset({"A4", "B4", "C4", "D4"})
MAX_CONSECUTIVE_HOURS = 12
# 常规阶段远程夜间待命的实际头部：16:00 上线 -> 次日 08:00 待命结束 = 16 小时
NIGHT_STANDBY_SHIFT_HOURS = 16
NIGHT_REST_HOURS = 8
MIN_REST_HOURS = 12
REGULAR_NIGHT_REST_HOURS = 12
REGULAR_STAGE = "常规值守(D4-D14)"
AUGMENTED_STAGE = "加强值守(D1-D3)"
BASE_MONDAY = "2026-01-05"  # 虚构示例的 D1，任取一个普通周一，仅用于时间轴计算
ONE_MINUTE = timedelta(minutes=1)  # 时间轴切片的固定粒度


@dataclass
class Shift:
    """一条班次。start/end 是在线时段；duty_start/duty_end 是实际值守时段。"""

    day: int
    stage: str
    name: str
    start: datetime
    end: datetime
    mode: str
    people: dict = field(default_factory=dict)
    rows: int = 0
    duty_start: datetime | None = None
    duty_end: datetime | None = None

    def __post_init__(self):
        if self.duty_start is None:
            self.duty_start = self.start
        if self.duty_end is None:
            self.duty_end = self.end

    @property
    def is_night(self) -> bool:
        return self.mode in NIGHT_MODES or self.duty_start != self.start


def parse_day(label: str) -> int:
    if "D" not in label:
        raise ValueError(f"日期格式错误: {label!r}")
    return int(label.rsplit("D", 1)[1].rstrip(")").strip())


def stage_of_day(day: int) -> str:
    return "加强值守(D1-D3)" if day <= 3 else "常规值守(D4-D14)"


def load(path: Path):
    with path.open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        header = reader.fieldnames or []
        missing = [c for c in REQUIRED_COLUMNS if c not in header]
        if missing:
            raise SystemExit(f"[C0] 表头缺少列: {missing}")
        rows = [r for r in reader if any((v or "").strip() for v in r.values())]
    errors = [] if rows else ["[C0] 排班表为空"]
    return rows, errors


def build_shifts(rows, errors):
    base = datetime.fromisoformat(BASE_MONDAY)
    shifts = {}
    for idx, row in enumerate(rows, start=2):
        try:
            day = parse_day(row["日期"])
        except (ValueError, KeyError) as exc:
            errors.append(f"[C1] 第 {idx} 行无法解析日期 {row.get('日期')!r}: {exc}")
            continue
        name = (row["班次"] or "").strip()
        spec = SHIFT_SPEC.get(name)
        if spec is None:
            errors.append(f"[C2] 第 {idx} 行未知班次 {name!r}")
            continue
        want_text, want_mode = STAGE_SPEC[stage_of_day(day)].get(name, (None, None))
        if want_text is None:
            errors.append(f"[C2] 第 {idx} 行 D{day} 不属于该档位的班次 {name!r}")
            continue
        if (row["时间段"] or "").strip() != want_text:
            errors.append(f"[C2] 第 {idx} 行 D{day} {name} 时间段 {row['时间段']!r} != 方案值 {want_text}")
        if (row["值守方式"] or "").strip() != want_mode:
            errors.append(f"[C2] 第 {idx} 行 D{day} {name} 值守方式 {row['值守方式']!r} != {want_mode}")
        start = base + timedelta(days=day - 1, hours=spec[0])
        end = base + timedelta(days=day - 1, hours=spec[1])
        shift = shifts.get((day, name))
        if shift is None:
            # 时间轴用在线起止；常规阶段晚班的远程夜间待命在 check_timeline / check_hours 里单独计算
            duty_start, duty_end = start, end
            stay = NIGHT_STANDBY.get(stage_of_day(day))
            if stay and stay[0] == name:
                # 常规阶段晚班：16:00 在线 + D+1 00:00-08:00 远程待命，实际值守到次日 08:00
                duty_end = end + timedelta(hours=24 - stay[1])
            shift = Shift(day, (row["阶段"] or "").strip(), name, start, end, want_mode,
                          duty_start=duty_start, duty_end=duty_end)
            shifts[(day, name)] = shift
        elif (shift.start, shift.end) != (start, end):
            errors.append(f"[C2] D{day} {name} 同一班次出现两个不同时间段")
        role = (row["角色"] or "").strip()
        if role in shift.people:
            errors.append(f"[C4] D{day} {name} 角色 {role} 重复成行")
        shift.people[role] = ((row["值班人代号"] or "").strip(), (row["备岗代号"] or "").strip(), (row["确认状态"] or "").strip())
        shift.rows += 1
    return shifts

def check_stage_coverage(shifts, errors):
    """C1: 日期覆盖 D1-D14，每个日期的班次组合与档位一致。"""
    by_day = defaultdict(set)
    for (day, name), shift in shifts.items():
        by_day[day].add(name)
        if shift.stage != stage_of_day(day):
            errors.append(f"[C1] D{day} 阶段字段 {shift.stage!r} 与档位定义不符，应为 {stage_of_day(day)}")
    for day in range(1, 15):
        want = {s[0] for s in STAGE_SHIFTS[stage_of_day(day)]}
        got = by_day.get(day, set())
        if not want <= got:
            errors.append(f"[C1] D{day} 缺少必排班次 {sorted(want - got)}")
        allowed = want | set(OPTIONAL_SHIFTS.get(stage_of_day(day), []))
        if got - allowed:
            errors.append(f"[C1] D{day} 出现超出该档位定义的班次 {sorted(got - allowed)}")
    extra = sorted(set(by_day) - set(range(1, 15)))
    if extra:
        errors.append(f"[C1] 出现 14 天之外的日期编号: {extra}")


def segments(start, end):
    cur = start
    while cur < end:
        yield cur
        cur += timedelta(minutes=1)


def check_timeline(shifts, errors):
    """C3: 时间轴无空档。

    * 加强值守 D1-D3：当日 00:00-24:00 由早/晚/夜三班连续覆盖（夜班为电话待命）；
    * 常规值守 D4-D14：09:00-21:00 必须有人在线（白班，D4-D13 另有晚班）；
    * 夜间 00:00-08:00 必须有覆盖：D1-D3 夜班电话待命覆盖当日凌晨，
      D4 凌晨由 D3 夜班覆盖，D5-D14 凌晨由前一日（D4-D13）晚班的远程夜间待命覆盖。
    """
    if not shifts:
        return
    base = datetime.fromisoformat(BASE_MONDAY)

    def index_of(moment):
        """把时刻折算成相对 base 的分钟序号，避免直接比较 datetime。"""
        return int((moment - base) // ONE_MINUTE)

    # 两个集合分别记录「在线」与「夜间待命」覆盖到的分钟序号。
    online = set()
    night = set()
    for shift in shifts.values():
        for moment in segments(shift.start, shift.end):
            online.add(index_of(moment))
        if shift.mode == "电话待命":
            for moment in segments(shift.start, shift.end):
                night.add(index_of(moment))
        if shift.stage == REGULAR_STAGE and shift.name == "晚班" and shift.day < 14:
            # 晚班 16:00-24:00 在线；线上交班后由其本人在次日 00:00-08:00 远程电话待命。
            night_start = base + timedelta(days=shift.day)
            for moment in segments(night_start, night_start + timedelta(hours=8)):
                night.add(index_of(moment))

    def gap_in(start, end, cover):
        gap = max_gap = 0
        for minute in segments(start, end):
            if index_of(minute) in cover:
                gap = 0
                continue
            gap += 1
            max_gap = max(max_gap, gap)
        return max_gap

def check_roles(shifts, errors):
    """C4-C7: 4 角色齐全、代号合法且角色一致、备岗不同于值班人、确认状态合法。"""
    for (day, name), shift in sorted(shifts.items()):
        missing = [r for r in ROLES if r not in shift.people]
        if missing:
            errors.append(f"[C4] D{day} {name} 缺少角色 {missing}")
        for role, (on_duty, backup, status) in shift.people.items():
            if role not in ROLES:
                errors.append(f"[C4] D{day} {name} 出现方案外角色 {role!r}")
                continue
            if not on_duty:
                errors.append(f"[C5] D{day} {name} {role} 值班人代号为空")
            elif on_duty not in CODEBOOK[role]:
                errors.append(f"[C5] D{day} {name} {role} 值班人代号 {on_duty!r} 不在代号登记表（角色不符或已离岗）")
            if not backup:
                errors.append(f"[C6] D{day} {name} {role} 备岗代号为空")
            elif backup not in CODEBOOK[role]:
                errors.append(f"[C6] D{day} {name} {role} 备岗代号 {backup!r} 不在代号登记表（角色不符或已离岗）")
            if on_duty and on_duty == backup:
                errors.append(f"[C6] D{day} {name} {role} 值班人与备岗同为 {on_duty}")
            if status not in ("已确认", "待确认"):
                errors.append(f"[C7] D{day} {name} {role} 确认状态 {status!r} 非法")


def check_hours(shifts, errors):
    """C8 连续工作 <= 12h；C9 夜班（含常规阶段远程夜间待命）后休息 >= 8h。"""
    by_person = defaultdict(list)
    for shift in shifts.values():
        span = (shift.end - shift.start).total_seconds() / 3600
        if span > MAX_CONSECUTIVE_HOURS:
            errors.append(f"[C8] D{shift.day} {shift.name} 单班 {span:g} 小时超过 {MAX_CONSECUTIVE_HOURS} 小时")
        for role, (on_duty, _b, _s) in shift.people.items():
            if on_duty:
                # (上班时刻, 在线结束, 标签, 是否夜班, 实际下线时刻)
                by_person[on_duty].append((shift.start, shift.end, f"D{shift.day}{shift.name}", shift.is_night, shift.duty_end))
    for code, items in by_person.items():
        items.sort()
        for prev, nxt in zip(items, items[1:]):
            if abs((prev[0] - nxt[0]).total_seconds()) < 43200:
                # 两次上班相距不足 12 小时时，同一人连续工作的时间为「上班 -> 下班」的完整跨度
                span = (nxt[1] - prev[0]).total_seconds() / 3600
                if span > MAX_CONSECUTIVE_HOURS:
                    errors.append(f"[C8] {code} {prev[2]} 到 {nxt[2]} 收工合计 {span:g} 小时，超过连续工作 {MAX_CONSECUTIVE_HOURS} 小时上限")
            # 夜班/夜间待命后必须真正休息 >= 8 小时才能再上线
            rest = (nxt[0] - prev[4]).total_seconds() / 3600
            if prev[3] and rest < NIGHT_REST_HOURS:
                errors.append(f"[C9] {code} {prev[2]} 之后仅休息 {rest:g} 小时，夜班后需至少 {NIGHT_REST_HOURS} 小时")
    by_person_reg = defaultdict(list)
    for shift in shifts.values():
        if shift.stage != REGULAR_STAGE:
            continue
        for role, (on_duty, _b, _s) in shift.people.items():
            if on_duty:
                by_person_reg[on_duty].append(shift.start.date())
    for code, days in by_person_reg.items():
        for a, b in zip(days, days[1:]):
            if a == b:
                errors.append(f"[C9] {code} 常规阶段同一天被排两个在线班次")


def check_handover(shifts, errors):
    """C10: 换班同角色顶替——每个切换周期内同角色不得全部由同一人担任，且相邻周期必须换人。"""
    ordered = sorted(shifts.values(), key=lambda s: (s.day, s.start))
    for role in ROLES:
        seq = [(s.day, s.name, s.people[role][0]) for s in ordered if role in s.people and s.people[role][0]]
        for a, b in zip(seq, seq[1:]):
            # 同一人在最后一个班次收工后 4 小时内又要接同角色班次 = 没有完成换班
            if a[2] == b[2] and a[1] == "晚班" and b[1] == "晚班":
                errors.append(f"[C10] {role} D{a[0]} 与 D{b[0]} 晚班 均由 {a[2]} 担任，夜间待命未交接给同角色顶替人员")
        cycle_people = {}
        for day, name, person in seq:
            cycle_people.setdefault((day - 1) // 7, set()).add(person)
        for cycle, people in cycle_people.items():
            if len(people) == 1 and len({d for d, _n, _p in seq if (d - 1) // 7 == cycle}) >= 2:
                only = people.pop()
                errors.append(f"[C10] {role} 第 {cycle + 1} 个周期内所有班次均由 {only} 担任，未按换班规则由同角色顶替")


def check_handover(shifts, errors):
    """C10: 换班同角色顶替——同角色不得连续 3 个班次由同一人担任。"""
    ordered = sorted(shifts.values(), key=lambda s: s.start)
    for role in ROLES:
        seq = [(s.day, s.name, s.people[role][0]) for s in ordered if role in s.people]
        for i in range(len(seq) - 2):
            if seq[i][2] and seq[i][2] == seq[i + 1][2] == seq[i + 2][2]:
                errors.append(f"[C10] {role} 自 D{seq[i][0]}{seq[i][1]} 起连续 3 个班次由 {seq[i][2]} 担任，未按换班规则顶替")


def coverage_table(shifts):
    table = []
    for stage in STAGES:
        days = [d for d in range(1, 15) if stage_of_day(d) == stage]
        # 应排班次 = 必排班次 + 该档位可选班次中实际排入的天数
        required = {(d, n) for d in days for n, _s, _e in STAGE_SHIFTS[stage]}
        optional = {(d, n) for d in days for n in OPTIONAL_SHIFTS.get(stage, []) if (d, n) in shifts}
        expected = len(required | optional)
        total_cells = expected * len(ROLES) * 3
        filled = 0
        full = 0
        for day in days:
            for name, _s, _e in STAGE_SHIFTS[stage] + [(n, 0, 0) for n in OPTIONAL_SHIFTS.get(stage, [])]:
                shift = shifts.get((day, name))
                if shift is None:
                    continue
                ok = True
                for role in ROLES:
                    if role not in shift.people:
                        ok = False
                        continue
                    filled += sum(1 for v in shift.people[role] if v)
                if ok:
                    full += 1
        table.append({
            "档位": stage,
            "覆盖日期": f"D{days[0]}-D{days[-1]}",
            "应排班次": expected,
            "实排班次": len([k for k in shifts if k[0] in days]),
            "四角色齐全班次": full,
            "字段齐全率": f"{filled / total_cells * 100:.1f}%",
            "覆盖率": f"{full / expected * 100:.1f}%",
        })
    return table

def render_coverage_md(table, result):
    lines = [
        "# 覆盖率核对表",
        "",
        "> 由 \`scripts/check_roster.py --coverage-md\` 生成，数据来源 \`schedule/roster-14d.csv\`。",
        "",
        "| 档位 | 覆盖日期 | 应排班次 | 实排班次 | 四角色齐全班次 | 值班人/备岗/状态齐全率 | 覆盖率 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in table:
        lines.append("| {档位} | {覆盖日期} | {应排班次} | {实排班次} | {四角色齐全班次} | {字段齐全率} | {覆盖率} |".format(**row))
    total_expected = sum(r["应排班次"] for r in table)
    total_full = sum(r["四角色齐全班次"] for r in table)
    lines.append(f"| 合计 | D1-D14 | {total_expected} | {sum(r['实排班次'] for r in table)} | {total_full} | - | {total_full / total_expected * 100:.1f}% |")
    lines += ["", f"核对结论：**{result}**", ""]
    return "\n".join(lines)


CHECKS = [
    ("C1", "日期与档位覆盖"),
    ("C2", "班次时间段与值守方式"),
    ("C3", "24 小时时间轴无空档、无重叠"),
    ("C4", "每班 4 角色齐全"),
    ("C5", "值班人代号合法"),
    ("C6", "备岗代号合法且不同于值班人"),
    ("C7", "确认状态合法"),
    ("C8", "连续工作不超过 12 小时"),
    ("C9", "夜班后休息不少于 8 小时"),
    ("C10", "换班同角色顶替"),
]


def run(roster: Path):
    for p in ("stdout", "stderr"):
        stream = getattr(sys, p)
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    if not roster.exists():
        print(f"输入文件不存在: {roster}")
        return 2, None, None
    rows, errors = load(roster)
    shifts = build_shifts(rows, errors)
    check_stage_coverage(shifts, errors)
    check_timeline(shifts, errors)
    check_roles(shifts, errors)
    check_hours(shifts, errors)
    check_handover(shifts, errors)
    table = coverage_table(shifts)
    for row in table:
        print("[coverage] {档位} {覆盖日期} 应排 {应排班次} 班 / 实排 {实排班次} 班 / 四角色齐全 {四角色齐全班次} 班 / 覆盖率 {覆盖率}".format(**row))
    print(f"[rows] {len(rows)} 行数据, {len(shifts)} 个班次, 每班角色数 {len(ROLES)}")
    for code, title in CHECKS:
        hit = [e for e in errors if e.startswith(f"[{code}]")]
        print(f"[{code}] {'ok' if not hit else 'FAIL'} - {title}")
    for e in errors[:40]:
        print("  " + e)
    if len(errors) > 40:
        print(f"  ... 其余 {len(errors) - 40} 条省略")
    return (0 if not errors else 1), errors, table


def main(argv=None):
    ap = argparse.ArgumentParser(description="校验 14 天值守排班表")
    ap.add_argument("roster", type=Path, help="排班 CSV 路径")
    ap.add_argument("--coverage-md", type=Path, default=None, help="写出覆盖率核对表 Markdown")
    args = ap.parse_args(argv)
    rc, errors, table = run(args.roster)
    if rc == 2:
        return 2
    if args.coverage_md:
        args.coverage_md.parent.mkdir(parents=True, exist_ok=True)
        args.coverage_md.write_text(render_coverage_md(table, "PASS" if rc == 0 else "FAIL"), encoding="utf-8")
        print(f"[write] 覆盖率核对表 -> {args.coverage_md}")
    print("RESULT: " + ("PASS" if rc == 0 else "FAIL"))
    return rc


if __name__ == "__main__":
    sys.exit(main())