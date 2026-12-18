#!/usr/bin/env python3
"""Графік відключень YASNO (Київ) у консолі. Черга визначається за адресою автоматично.

  python yasno.py           графік для твоєї адреси, оновлюється кожні 5 хв (вийти: Ctrl+C)
  python yasno.py -w 2      оновлювати кожні 2 хвилини
  python yasno.py --once    показати один раз і вийти
  python yasno.py --setup   змінити адресу
  python yasno.py 33.1      вказати чергу вручну
  python yasno.py all       усі черги
"""
import argparse
import http.client
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

try:
    from zoneinfo import ZoneInfo
    KYIV = ZoneInfo("Europe/Kyiv")
except Exception:  # на Windows без пакета tzdata
    KYIV = None  # беремо час комп'ютера

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
os.system("")  # вмикає кольори в консолі Windows

VERSION = "18.12-d"  # видно внизу картки: так зрозуміло, яка версія файлу запущена
URL = ("https://app.yasno.ua/api/blackout-service/public/shutdowns/"
       "regions/25/dsos/902/planned-outages")  # 25 = Київ, 902 = ДТЕК
STATUS = {
    "WaitingForSchedule": "графіка ще немає (YASNO його ще не опублікував)",
    "EmergencyShutdowns": "ЕКСТРЕНІ відключення, графік не діє",
}


# ── адреса → черга (визначається автоматично) ────────────────────────
ADDR_URL = "https://app.yasno.ua/api/blackout-service/public/shutdowns/addresses/v2"
HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "yasno_config.json")  # твоя адреса (не потрапляє в git)
CACHE = os.path.join(HERE, ".yasno_cache.json")   # ID будинку й остання черга
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
           "Accept": "application/json", "Referer": "https://yasno.ua", "Origin": "https://yasno.ua"}


def addr_api(endpoint, **params):
    query = urllib.parse.urlencode({"regionId": 25, "dsoId": 902, **params})
    req = urllib.request.Request(f"{ADDR_URL}/{endpoint}?{query}", headers=HEADERS)
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


def load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_json(path, data):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
    except OSError:
        pass


LOOKALIKE = str.maketrans("ABCEHIKMOPTX", "АВСЕНІКМОРТХ")  # латиниця → схожа кирилиця


def norm(value):
    """14-а, 14А, 14/a → однаковий вигляд для порівняння."""
    return re.sub(r"[\s\-/.\\]", "", str(value).upper().translate(LOOKALIKE))


def find_houses(street_id, house):
    """{id: номер} будинків вулиці. Шукає за повним номером, цифрами, першою цифрою."""
    digits = re.match(r"\d*", house).group()
    found = {}
    for q in dict.fromkeys([house, digits, digits[:1]]):
        if not q:
            continue
        houses = addr_api("houses", streetId=street_id, query=q)
        found.update({h["id"]: h["value"] for h in houses})
        if any(norm(h["value"]) == norm(house) for h in houses):
            break
        time.sleep(0.2)
    return found


def pick_house(found, house):
    return next((i for i, v in found.items() if norm(v) == norm(house)), None)


def setup():
    """Одноразове налаштування: питає вулицю й будинок, зберігає в yasno_config.json."""
    print("Налаштування адреси (Київ). Скасувати: Ctrl+C\n")
    try:
        while True:
            query = input("Вулиця (частина назви): ").strip()
            streets = addr_api("streets", query=query)[:9] if query else []
            if not streets:
                print("Нічого не знайдено, спробуй ще.\n")
                continue
            for i, st in enumerate(streets, 1):
                print(f"  {i}. {st['value']}")
            pick = input("Номер зі списку (Enter = знову шукати): ").strip()
            if not (pick.isdigit() and 1 <= int(pick) <= len(streets)):
                print()
                continue
            street = streets[int(pick) - 1]
            while True:
                house = input("Номер будинку (Enter = обрати іншу вулицю): ").strip()
                if not house:
                    print()
                    break
                found = find_houses(street["id"], house)
                house_id = pick_house(found, house)
                if house_id is not None:
                    cfg = {"street_id": street["id"], "street": street["value"],
                           "house": found[house_id]}
                    save_json(CONFIG, cfg)
                    print(f"\nЗбережено: {cfg['street']}, {cfg['house']}\n")
                    return cfg
                if not found:
                    print("YASNO не повернув жодного будинку цієї вулиці. Спробуй іншу вулицю.")
                    continue
                digits = re.match(r"\d*", house).group()
                similar = [v for v in found.values() if norm(v).startswith(digits)] or list(found.values())
                print("Такого будинку немає. Є: " + ", ".join(sorted(similar, key=norm)[:40]))
    except (OSError, ValueError, KeyError, EOFError) as e:
        print(f"Не вдалося: {e}")
        return {}


def resolve_group(cfg):
    """Черга за адресою. Повертає (черга або None, примітка). Без мережі бере останню відому."""
    cache = load_json(CACHE)
    key = f"{cfg['street_id']}/{cfg['house']}"
    if cache.get("key") != key:
        cache = {}
    try:
        house_id = cache.get("house_id")
        if house_id is None:
            house_id = pick_house(find_houses(cfg["street_id"], cfg["house"]), cfg["house"])
            if house_id is None:
                raise ValueError(f"будинок {cfg['house']} не знайдено")
        g = addr_api("group", streetId=cfg["street_id"], houseId=house_id)
        if g.get("group") is None or g.get("subgroup") is None:
            raise ValueError("YASNO не повернув чергу для цього будинку")
        group = f"{g['group']}.{g['subgroup']}"
    except (OSError, ValueError, KeyError, TypeError) as e:
        return cache.get("group"), f"{YELLOW}(без оновлення: {e}){END}"
    note = ""
    if cache.get("group") and cache["group"] != group:
        note = f"{YELLOW}змінилась: {cache['group']} → {group}{END}"
    save_json(CACHE, {"key": key, "house_id": house_id, "group": group})
    return group, note


# ── кольори (спокійна пастель) ───────────────────────────────────────
def rgb(r, g, b):
    return f"\033[38;2;{r};{g};{b}m"


GREEN, RED, YELLOW = rgb(150, 215, 150), rgb(245, 140, 130), rgb(240, 215, 130)
CREAM, GRAY, FRAME = rgb(235, 230, 215), rgb(150, 155, 170), rgb(95, 100, 118)
BOLD, END = "\033[1m", "\033[0m"
TONE = {"on": GREEN, "off": RED, "warn": YELLOW}


# ── дані ─────────────────────────────────────────────────────────────
def fetch():
    req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def hhmm(m):
    return f"{m // 60:02d}:{m % 60:02d}"


def duration(m):
    h, m = divmod(m, 60)
    return " ".join(p for p in (f"{h} год" if h else "", f"{m} хв" if m or not h else "") if p)


def outages(day):
    """Проміжки без світла (у хвилинах від півночі), сусідні склеєні."""
    result = []
    for s in sorted(day.get("slots", []), key=lambda s: s["start"]):
        if s["type"] != "Definite":
            continue
        if result and result[-1][1] >= s["start"]:
            result[-1][1] = max(result[-1][1], s["end"])
        else:
            result.append([s["start"], s["end"]])
    return result


def day_date(day):
    """Дата дня з відповіді API (у київському часі), або None."""
    raw = day.get("date") or ""
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is not None and KYIV is not None:
            dt = dt.astimezone(KYIV)
        return dt.date()
    except ValueError:
        return None


def day_of(info, date, key=None):
    """День за справжньою датою, а не за ключем today/tomorrow.
    Близько 00:00 YASNO ще може віддавати вчорашнє як today, а сьогоднішнє як tomorrow."""
    for k in ("today", "tomorrow"):
        day = info.get(k) or {}
        if day_date(day) == date:
            return day
    day = info.get(key) or {}  # день без поля date (напр. екстрені) — за ключем
    return day if key and day and day_date(day) is None else {}


def known(day, date):
    return (day_date(day) == date
            and day.get("status") in ("ScheduleApplies", "NoOutages"))


# ── малювання карток ─────────────────────────────────────────────────
def strip(s):
    return re.sub(r"\033\[[0-9;]*m", "", s)


def vlen(s):
    return len(strip(s))


def pad(s, w):
    return s + " " * max(0, w - vlen(s))


def clip(s, w):
    """Обрізає рядок до w видимих символів, не ламаючи ANSI-коди."""
    if vlen(s) <= w:
        return s
    out, n, i = [], 0, 0
    while i < len(s) and n < w - 1:
        m = re.match(r"\033\[[0-9;]*m", s[i:])
        if m:
            out.append(m.group())
            i += m.end()
        else:
            out.append(s[i])
            n += 1
            i += 1
    return "".join(out) + "…" + END


def card(title, lines, width):
    inner = width - 4
    lines = [clip(l, inner) for l in lines]
    head = f"╭─ {title} " if title else "╭"
    top = f"{FRAME}{head}{'─' * (width - vlen(head) - 1)}╮{END}"
    body = [f"{FRAME}│{END} {pad(l, inner)} {FRAME}│{END}" for l in lines]
    return [top, *body, f"{FRAME}╰{'─' * (width - 2)}╯{END}"]


def status(info, now):
    """(тон, заголовок, рядки пояснення)."""
    date, minute = now.date(), now.hour * 60 + now.minute
    today = day_of(info, date, "today")
    tomorrow = day_of(info, date + timedelta(days=1), "tomorrow")
    if today.get("status") == "EmergencyShutdowns":
        return "off", "! ЕКСТРЕНІ ВІДКЛЮЧЕННЯ", ["Світло вимикають поза графіком."]
    if not known(today, date):
        return "warn", "? ГРАФІКА ЩЕ НЕМАЄ", ["На сьогодні його ще не опублікували."]
    off = outages(today)
    horizon = 1440
    if known(tomorrow, date + timedelta(days=1)):
        horizon = 2880
        for x, y in outages(tomorrow):
            if off and off[-1][1] >= x + 1440:
                off[-1][1] = y + 1440
            else:
                off.append([x + 1440, y + 1440])
    current = next(((x, y) for x, y in off if x <= minute < y), None)
    if current:
        tone, word, end, verb = "off", "● СВІТЛА НЕМАЄ", current[1], "Увімкнуть"
    else:
        tone, word, verb = "on", "● СВІТЛО Є", "Вимкнуть"
        end = next((x for x, _ in off if x > minute), None)
    if end is None or end >= horizon:
        if tone == "off" and horizon == 1440:
            return tone, word, ["Світла немає до кінця доби.", "Графік на завтра ще не опубліковано."]
        if horizon == 1440:
            return tone, word, ["До кінця доби змін немає.", "Графік на завтра ще не опубліковано."]
        return tone, word, ["Змін у відомому графіку", "немає."]
    when = hhmm(end % 1440) + (" завтра" if end >= 1440 else "")
    return tone, word, [f"{verb} через", f"{BOLD}{duration(end - minute)}{END}  (о {when})"]


def segments(day, now_min):
    off, segs, t = outages(day), [], 0
    for x, y in off:
        if x > t:
            segs.append((t, x, True))
        segs.append((x, y, False))
        t = y
    if t < 1440:
        segs.append((t, 1440, True))
    lines = []
    for x, y, on in segs:
        color, word = (GREEN, "світло є") if on else (RED, "немає світла")
        hours = max(1, int((y - x) / 60 + 0.5))  # 1 повний блок = 2 год, півблок = 1 год
        bar = "█" * (hours // 2) + ("▌" if hours % 2 else "")
        here = now_min is not None and x <= now_min < y
        mark = f"{BOLD}{CREAM}▶{END}" if here else f"{color}●{END}"
        line = f"{mark} {hhmm(x)}–{hhmm(y)}  {color}{word:<12}{END}  {pad(duration(y - x), 12)}{color}{bar}{END}"
        if now_min is not None and y <= now_min:
            line = f"{GRAY}{strip(line)}{END}"
        lines.append(line)
    return lines


def mode_line(day):
    """Працюють графіки чи ні (екстрені відключення)."""
    st = day.get("status", "")
    if st == "ScheduleApplies":
        return f"{GREEN}✓ графіки працюють{END}"
    if st == "NoOutages":
        return f"{GREEN}✓ відключень не заплановано{END}"
    if st == "EmergencyShutdowns":
        return f"{RED}{BOLD}! ЕКСТРЕНІ відключення — графіки не діють{END}"
    if st == "WaitingForSchedule":
        return f"{YELLOW}… графіка ще немає{END}"
    return f"{GRAY}режим невідомий{END}"


def placeholder(st):
    """Заглушка для дня без графіка: один рядок з відступами зверху й знизу."""
    if st == "EmergencyShutdowns":
        text = f"{RED}●{END} {RED}{BOLD}екстрені відключення · графік не діє{END}"
    elif st == "WaitingForSchedule":
        text = f"{YELLOW}●{END} {YELLOW}очікуємо графік від YASNO{END}"
    else:
        text = f"{GRAY}● даних ще немає{END}"
    return ["", text, ""]


def group_key(g):
    return [int(x) if x.isdigit() else 10**6 for x in g.split(".")], g


def show(data, group, note="", place="", now=None):
    now = now or datetime.now(KYIV)
    W = 62
    if group and group not in data:
        print(f"Черги {group} немає. Є: {', '.join(data)}")
        return
    if not group:
        lines = []
        for g in sorted(data, key=group_key):
            today = day_of(data[g], now.date(), "today")
            t = ", ".join(f"{hhmm(x)}–{hhmm(y)}" for x, y in outages(today))
            lines.append(f"{CREAM}{g:<6}{END}{(t or 'без відключень') if known(today, now.date()) else 'невідомо'}")
        print("\n".join(card("УСІ ЧЕРГИ · сьогодні", lines, W)))
        return

    info = data[group]
    tone, word, sub = status(info, now)

    lines = ["", f"{BOLD}{TONE[tone]}{word}{END}", "", *sub, "", mode_line(day_of(info, now.date(), "today")), f"{GRAY}черга {group}{' · ' + place if place else ''}{END}" + (f"  {note}" if note else "")]
    print()
    print("\n".join(card(f"ЗАРАЗ {now:%H:%M}", lines, W)))

    for key, title, shift in (("today", "СЬОГОДНІ", 0), ("tomorrow", "ЗАВТРА", 1)):
        date = now.date() + timedelta(days=shift)
        day = day_of(info, date, key)
        if known(day, date):
            lines = segments(day, now.hour * 60 + now.minute if shift == 0 else None)
        else:
            lines = placeholder(day.get("status", ""))
        print("\n".join(card(f"{title} {date:%d.%m}", lines, W)))
    print(f"{GRAY}  дані YASNO · ▶ зараз · блок = 2 год · {VERSION}{END}\n")


def main():
    p = argparse.ArgumentParser(description="Графік відключень YASNO, Київ")
    p.add_argument("group", nargs="?", help="черга вручну (напр. 33.1); all = усі; без нього — за адресою")
    p.add_argument("-w", "--watch", type=int, default=5, metavar="ХВ", help="оновлювати кожні N хвилин (типово 5)")
    p.add_argument("--once", action="store_true", help="показати один раз і вийти, без автооновлення")
    p.add_argument("--setup", action="store_true", help="змінити адресу")
    args = p.parse_args()
    if args.group and args.group.lower() == "all":
        args.group = "all"

    cfg = {}
    if args.group is None:
        cfg = {} if args.setup else load_json(CONFIG)
        if not cfg:
            cfg = setup()
        if not cfg:
            sys.exit("Адресу не задано. Запусти ще раз або вкажи чергу: python yasno.py 33.1")
    while True:
        try:
            data = fetch()
            note, place = "", ""
            if args.group is None:
                group, note = resolve_group(cfg)
                place = f"{cfg['street']} {cfg['house']}"
                if group is None:
                    raise ValueError("не вдалося визначити чергу: " + strip(note))
            else:
                group = args.group
            if not args.once:
                print("\033[2J\033[H", end="")
            if group != "all" and group not in data and args.group is not None:
                sys.exit(f"Черги {group} немає. Є: {', '.join(data)}")  # ручна черга невалідна — виходимо
            now = datetime.now(KYIV)  # один момент часу для всього виводу
            show(data, None if group == "all" else group, note, place, now)
            if not args.once:
                print(f"{GRAY}  оновлено {now:%H:%M} · наступне через {max(args.watch, 1)} хв · Ctrl+C — вихід{END}")
        except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException) as e:
            print(f"Не вдалося отримати графік: {e}")
        if args.once:
            break
        time.sleep(max(args.watch, 1) * 60)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass