"""픽셀 마을의 놀이 부분: 코인, 하루 수입, 섬 레벨, 건물 올리기, 꾸미기, 부탁, 탐험선 값.

- 코인은 실제 기록(노트, 설치, 처음 써 본 도구, 사용 횟수)에서 계산하고 여기에 하루 수입과 부탁 보상을 더한다.
  모으기만 할 때보다 처음 써 볼 때 가장 많이 준다. 기록마다 가장 많았던 수를 기억해, 노트를 지워도 줄지 않는다.
- 쓴 코인은 따로 적지 않고 지금 있는 건물 단계와 꾸미기 값으로 계산한다. 그래서 치우거나 단계를 내리면 값이 그대로 돌아온다.
  탐험선 값만 받은 코인(got)에서 바로 뺀다. 빈손으로 돌아오면 돌려준다.
- 빈 터는 코인으로 살 수 없다. 도구를 실제로 설치해야 건물이 된다.
- 섬 레벨은 그 분야의 노트와 도구 기록에서 나오고 줄지 않는다. 섬 레벨을 모두 더한 것이 마을 등급이다.
- 꾸미기는 둘레의 도구마다 하루 수입을 더한다. 같은 꾸미기는 도구 하나에 한 번만 센다 (한 가지로 도배하지 않고 자리를 고르게).
- 도구는 구획 안에서 처음 받은 자리를 계속 지킨다. 새 도구는 비어 있는 가장 앞자리에 들어간다.
저장은 notes/_village.json 하나. 못 읽으면 덮어쓰지 않고 마을만 보여 준다.
"""
import json
import threading
from datetime import datetime, timedelta

from . import config, installed, pipeline as P, toolbox as T

FILE = "_village.json"
PER = {"notes": 5, "built": 40, "tried": 100, "uses": 5}
INCOME = (5, 15, 30)          # 단계별 하루 수입. 최근 RECENT일 안에 쓴 도구는 두 배, 깔고 한 번도 안 쓴 도구는 0
LEVEL_COST = (0, 150, 400)    # 2단계·3단계로 올리는 값
RECENT, MAX_DAYS = 14, 7
XP = {"notes": 1, "found": 2, "decided": 2, "built": 5, "tried": 15}   # 섬 점수: 노트, 밖에서 찾은 도구, 정한 도구, 설치, 써 봄
ISLAND = (1, 4, 10, 20, 35, 55, 80, 110, 150, 200)   # 섬 1~10레벨에 필요한 점수. 하루 수입은 레벨 수만큼
RANKS = ((0, "야영지"), (15, "작은 마을"), (45, "마을"), (75, "큰 마을"), (110, "도시"))   # 섬 레벨의 합
SHIP_PRICE, MAX_TRIPS = 80, 300
REWARD = 30                   # 부탁 하나
TRIED = ("쓰는 중", "써 봄")     # 사용 횟수가 기록되지 않는 도구(MCP·Codex)는 창고 상태로 안다
SHOP = {   # 이름, 값, 살 수 있는 등급, 닿는 곳(4: 앞뒤·양옆, 8: 둘레, 0: 섬 전체), 도구마다 더하는 하루 수입, 건물만인가
    "flower": ("꽃밭", 20, 0, 4, 1, False), "tree": ("나무", 25, 0, 4, 1, False), "bench": ("벤치", 30, 0, 8, 1, False),
    "lamp": ("가로등", 40, 0, 8, 3, True), "well": ("우물", 120, 0, 8, 2, False), "cat": ("고양이", 200, 0, 8, 3, False),
    "fountain": ("분수", 300, 1, 0, 1, False), "windmill": ("풍차", 500, 2, 0, 10, True),
}
WIDE = 5   # 섬 한 줄의 자리 수. 뒷줄 왼쪽은 상징물(회관은 안내판까지)이 차지한다 (village.js의 layout과 같다)
MAX_DECOS = 200
_lock = threading.Lock()
_READ_ERROR = (f"마을 저장 파일(notes/{FILE})을 읽지 못해 저장하지 않았습니다. 지금까지 꾸민 마을을 덮어쓰지 않으려고 멈췄습니다. "
               f"계속되면 notes/{FILE}.bak으로 되돌리세요.")


def _read() -> tuple[dict | None, str | None]:
    """(저장된 마을, 원문). 처음이면 (None, None). 있는데 못 읽으면 UserError."""
    try:
        text = (config.NOTES_DIR / FILE).read_text(encoding="utf-8")
        data = json.loads(text)
        datetime.fromisoformat(data["income_at"])
        if all(isinstance(data[k], t) for k, t in
               (("peak", dict), ("got", int), ("levels", dict), ("seats", dict), ("decos", list), ("quests", list), ("done", list))):
            return data, text
    except FileNotFoundError:
        return None, None
    except (OSError, ValueError, KeyError, TypeError):
        pass
    raise P.UserError(_READ_ERROR)


def _write(st: dict, old: str | None) -> None:
    config.NOTES_DIR.mkdir(parents=True, exist_ok=True)
    if old is not None:
        P._write_atomic(config.NOTES_DIR / f"{FILE}.bak", old)
    P._write_atomic(config.NOTES_DIR / FILE, json.dumps(st, ensure_ascii=False, indent=1))


def _facts(base: dict) -> dict:
    """마을 계산에 쓰는 실제 기록. buildings: {키: 도구}, names: {키: 설치한 이름}.
    키는 노트를 더하거나 지우면 바뀔 수 있어(노트 밖 도구 ↔ 창고 도구) 건물 단계와 부탁은 설치한 이름으로 적어 둔다."""
    built = {t["key"]: t for t in base["tools"] if t["installed"]}
    built |= dict(zip(_extra_keys(base), base["extra"]))
    tried = {k for k, t in built.items() if t["uses"] or t.get("status") in TRIED}
    return {"buildings": built, "names": {k: t.get("installed_as") or t["name"].lower() for k, t in built.items()}, "built": len(built), "tried_keys": tried, "tried": len(tried),
            "idle": {k for k, t in built.items() if t["uses"] == 0 and k not in tried},   # 깔고 한 번도 안 씀 (기록이 없는 것은 빼고)
            "uses": sum(t["uses"] or 0 for t in built.values()), "xp": _xp(base, tried),
            "notes": sum(m.get("status") == "done" and m.get("kind") != "bundle" for m in P.list_notes()),
            "decided": {t["key"] for t in base["tools"] if t["status"]}}


def _xp(base: dict, tried: set) -> dict[str, dict]:
    """섬마다 점수가 되는 기록의 수 {구획: {notes, found, decided, built, tried}}"""
    out = {z: dict.fromkeys(XP, 0) for z in (*T.THEMES, "extra", "know")}
    notes: dict[str, set] = {}
    for t in base["tools"]:
        n = out[t["theme"]]
        notes.setdefault(t["theme"], set()).update(s["id"] for s in t["sources"])
        n["found"] += not t["sources"]
        n["decided"] += bool(t["status"])
        n["built"] += bool(t["installed"])
        n["tried"] += t["key"] in tried
    for z, ids in notes.items():
        out[z]["notes"] = len(ids)
    out["extra"].update(built=len(base["extra"]), tried=len(tried & set(_extra_keys(base))))
    out["know"]["notes"] = len(base["knowledge"])
    return out


def _extra_keys(base: dict) -> list[str]:
    return [f"extra:{t['name'].lower()}" for t in base["extra"]]


def _seat(seats: dict, decos: list, base: dict) -> dict:
    """{도구 키: [구획, 자리 번호]}. 받은 자리는 그대로 두고, 새 도구, 구획을 옮긴 도구, 없는 사이 자리에 꾸미기가 놓인 도구만 빈자리를 받는다."""
    decorated = {(d["zone"], d["n"]) for d in decos}
    taken = {tuple(v) for v in seats.values()} | decorated
    new = sorted(base["tools"], key=lambda t: (t["sources"][-1]["date"] if t.get("sources") else "", t["key"]))
    for key, zone in [(t["key"], t["theme"]) for t in new] + [(k, "extra") for k in _extra_keys(base)]:
        if seats.get(key, [""])[0] != zone or tuple(seats[key]) in decorated:
            n = next(n for n in range(len(taken) + 1) if (zone, n) not in taken)
            seats[key] = [zone, n]
            taken.add((zone, n))
    return seats


def _level(st: dict, name: str) -> int:
    n = st["levels"].get(name)
    return n if n in (2, 3) else 1


def _coins(st: dict, facts: dict) -> int:
    return sum(PER[k] * st["peak"][k] for k in PER) + st["got"] - _spent(st, facts)


def _spent(st: dict, facts: dict) -> int:
    """지금 서 있는 건물의 단계와 꾸미기 값. 설치를 지우면 그 건물에 쓴 코인이 돌아오고, 다시 설치하면 단계도 돌아온다."""
    return sum(sum(LEVEL_COST[:_level(st, n)]) for n in set(facts["names"].values())) + sum(SHOP[d["type"]][1] for d in st["decos"] if d["type"] in SHOP)


def _island(st: dict, zone: str) -> int:
    return sum(st["xp"].get(zone, 0) >= need for need in ISLAND)


def _cell(zone: str, n: int) -> tuple[int, int]:
    """자리 번호 → 섬 위의 (줄, 칸)"""
    return divmod(n + (3 if zone == "hall" else 2), WIDE)


def _deco_gain(st: dict, facts: dict, base: dict) -> dict[str, int]:
    """꾸미기마다 더하는 하루 수입 {꾸미기 id: 코인}. 문 닫힌 건물(깔고 안 씀)과 '안 맞음'은 세지 않는다."""
    spots: dict[str, list] = {}
    for t in [*base["tools"], *({"key": k} for k in _extra_keys(base))]:
        built = t["key"] in facts["buildings"]
        if t["key"] not in facts["idle"] and (built or t["status"] != "안 맞음"):
            zone, n = st["seats"][t["key"]]
            spots.setdefault(zone, []).append((*_cell(zone, n), built, t["key"]))
    out, counted = {}, set()
    for d in st["decos"]:
        _, _, _, reach, bonus, only_built = SHOP[d["type"]]
        row, col = _cell(d["zone"], d["n"])
        near = {key for r, c, built, key in spots.get(d["zone"], ()) if (built or not only_built) and (
            not reach or max(abs(r - row), abs(c - col)) == 1 and (reach == 8 or r == row or c == col))}
        fresh = {(d["type"], key) for key in near} - counted
        counted |= fresh
        out[d["id"]] = bonus * len(fresh)
    return out


def _daily(st: dict, facts: dict, base: dict) -> dict[str, int]:
    recent = (datetime.now() - timedelta(days=RECENT)).strftime("%Y-%m-%d")
    return {"islands": sum(_island(st, z) for z in facts["xp"]),
            "buildings": sum(INCOME[_level(st, facts["names"][k]) - 1] * (2 if t["last_used"] >= recent else 1)
                             for k, t in facts["buildings"].items() if k not in facts["idle"]),
            "decos": sum(_deco_gain(st, facts, base).values())}


def _income(st: dict, facts: dict, base: dict) -> tuple[int, float]:
    """쌓인 수입 (받을 수 있는 코인, 1코인 아래 나머지까지). 최대 MAX_DAYS일치."""
    days = min(max((datetime.now() - datetime.fromisoformat(st["income_at"])).total_seconds() / 86400, 0), MAX_DAYS)
    daily = sum(_daily(st, facts, base).values())
    return int(daily * days), daily * days


def _rank(st: dict, facts: dict) -> int:
    total = sum(_island(st, z) for z in facts["xp"])
    return max(i for i, (need, _) in enumerate(RANKS) if total >= need)


def _quest(q: dict, facts: dict) -> dict | None:
    """화면에 보일 부탁 (이루어졌는지까지). 더는 할 수 없는 부탁이면 None."""
    kind, base = q.get("kind"), set(q.get("base", []))   # base: 부탁을 받을 때 이미 있던 것
    if kind == "try":
        t = facts["buildings"].get(q.get("key"))
        return t and {"text": f"{t['name']} 한 번 써 보기", "now": int(q["key"] in facts["tried_keys"]), "goal": 1, "key": q["key"]}
    text, now, goal = {"decide": ("빈 터 3곳 정하기 ('써 볼 것'이나 '안 맞음' 표시)", facts["decided"], 3),
                       "build": ("빈 터에 새 건물 하나 세우기 (도구 설치)", set(facts["names"].values()), 1)}.get(kind, ("", set(), 0))
    return {"text": text, "now": min(len(now - base), goal), "goal": goal} if goal else None


def _refill(st: dict, facts: dict) -> None:
    """부탁은 종류마다 하나: 안 써 본 도구 써 보기, 빈 터 정하기, 건물 세우기."""
    st["quests"] = [q for q in st["quests"] if isinstance(q, dict) and _quest(q, facts)]
    kinds = {q["kind"] for q in st["quests"]}
    new = [{"id": f"try:{k}", "kind": "try", "key": k} for k in sorted(facts["idle"]) if f"try:{k}" not in st["done"]][:1]
    new += [{"id": "decide", "kind": "decide", "base": sorted(facts["decided"])},
            {"id": "build", "kind": "build", "base": sorted(set(facts["names"].values()))}]
    st["quests"] += [q for q in new if q["kind"] not in kinds]


def _load(facts: dict, base: dict) -> tuple[dict, str | None]:
    """저장을 읽고 실제 기록에 맞춘다. 처음이거나 달라졌으면 적어 둔다."""
    st, old = _read()
    if st is None:
        st = {"peak": {}, "got": 0, "income_at": datetime.now().isoformat(timespec="seconds"),
              "levels": {}, "seats": {}, "decos": [], "quests": [], "done": []}
    before = json.dumps(st, sort_keys=True)
    st["peak"] = {k: max(st["peak"].get(k, 0), facts[k]) for k in PER}
    for k, kind in (("xp", dict), ("trips", list)):   # 전에 저장한 마을에는 없는 칸
        st[k] = st[k] if isinstance(st.get(k), kind) else kind()
    st["xp"] = {z: max(st["xp"].get(z, 0), sum(XP[k] * n for k, n in parts.items())) for z, parts in facts["xp"].items()}
    st["ship"] = st.get("ship") or None
    st["decos"] = [d for d in st["decos"] if isinstance(d, dict) and d.get("type") in SHOP]
    _seat(st["seats"], st["decos"], base)
    _refill(st, facts)
    if old is None or json.dumps(st, sort_keys=True) != before:
        _write(st, old)
    return st, old


def _view(st: dict, facts: dict, base: dict) -> dict:
    rank, gain = _rank(st, facts), _deco_gain(st, facts, base)
    levels = {z: _island(st, z) for z in facts["xp"]}
    return {
        "coins": max(_coins(st, facts), 0), "income": _income(st, facts, base)[0], "daily": _daily(st, facts, base),
        "islands": {z: {"level": lv, "xp": st["xp"][z], "from": ISLAND[lv - 1] if lv else 0, "next": ISLAND[lv] if lv < len(ISLAND) else None,
                        "parts": facts["xp"][z]} for z, lv in levels.items()}, "xp_each": XP,
        "ship": {"price": SHIP_PRICE, "at": st["ship"] and st["ship"]["zone"], "trips": st["trips"][::-1]},
        "levels": {k: _level(st, n) for k, n in facts["names"].items()}, "level_cost": LEVEL_COST, "level_income": INCOME,
        "rank": {"index": rank, "name": RANKS[rank][1], "tried": facts["tried"], "total": sum(levels.values()), "need": RANKS[rank][0],
                 "next": RANKS[rank + 1][0] if rank + 1 < len(RANKS) else None, "next_name": RANKS[rank + 1][1] if rank + 1 < len(RANKS) else ""},
        "decos": [{**d, "gain": gain[d["id"]]} for d in st["decos"]], "quests": [{"id": q["id"], "reward": REWARD, **_quest(q, facts)} for q in st["quests"]],
        "shop": [{"type": k, "name": n, "price": p, "rank": r, "rank_name": RANKS[r][1], "open": rank >= r, "reach": reach, "bonus": bonus,
                  "built": built} for k, (n, p, r, reach, bonus, built) in SHOP.items()],
        "earned": {k: {"count": st["peak"][k], "each": PER[k]} for k in PER},
    }


def village() -> dict:
    base = installed.village()
    facts = _facts(base)
    with _lock:
        try:
            st = _load(facts, base)[0]
            game, error, seats = _view(st, facts, base), "", st["seats"]
        except P.UserError as e:
            game, error, seats = None, str(e), _seat({}, [], base)
    return {**base, "notes": facts["notes"], "idle": sorted(facts["idle"]), "tried": sorted(facts["tried_keys"]),
            "seats": seats, "game": game, "game_error": error}


def _spot(st: dict, base: dict, zone: str, n: int | None, skip: str = "") -> dict:
    if not (zone in (*T.THEMES, "extra", "hall") and isinstance(n, int) and 0 <= n < 400):
        raise P.UserError("놓을 수 없는 자리입니다")
    here = [t["key"] for t in base["tools"]] + _extra_keys(base)   # 노트를 지워 사라진 도구의 자리는 비어 있다
    if [zone, n] in [st["seats"][k] for k in here] or any((d["zone"], d["n"]) == (zone, n) and d["id"] != skip for d in st["decos"]):
        raise P.UserError("이미 차 있는 자리입니다")
    return {"zone": zone, "n": n}


def sail(zone: str) -> dict:
    """탐험선 값을 내고 배를 띄운다. 무엇을 가져올지는 voyage.py가 정하고, 끝나면 dock()을 부른다."""
    if zone not in T.THEMES[:-1]:
        raise P.UserError("탐험할 수 없는 곳입니다")
    base = installed.village()
    facts = _facts(base)
    with _lock:
        st, old = _load(facts, base)
        if st["ship"]:
            raise P.UserError("탐험선이 이미 나가 있습니다")
        if (short := SHIP_PRICE - _coins(st, facts)) > 0:
            raise P.UserError(f"코인이 {short}개 모자랍니다")
        st["got"] -= SHIP_PRICE
        st["ship"] = {"zone": zone, "paid": SHIP_PRICE}
        _write(st, old)
        return _view(st, facts, base)


def dock(trip: dict | None = None) -> None:
    """배가 돌아왔다. trip: 가져온 도구. 빈손이면(실패, 불러들임, 앱이 꺼짐) 값을 돌려준다."""
    with _lock:
        st, old = _read()
        if not st or not st.get("ship"):
            return
        if trip:
            st["trips"] = [*st["trips"], trip][-MAX_TRIPS:]
        else:
            st["got"] += st["ship"]["paid"]
        st["ship"] = None
        _write(st, old)


def trips() -> list[dict]:
    try:
        return (_read()[0] or {}).get("trips") or []
    except P.UserError:
        return []


def act(do: str, key: str = "", id: str = "", type: str = "", zone: str = "", n: int | None = None) -> dict:
    base = installed.village()
    facts = _facts(base)
    with _lock:
        st, old = _load(facts, base)
        coins, name = _coins(st, facts), facts["names"].get(key)
        gained = 0

        def pay(price: int) -> None:
            if coins < price:
                raise P.UserError(f"코인이 {price - coins}개 모자랍니다")

        if do == "collect":
            gained, exact = _income(st, facts, base)
            if gained:   # 1코인이 안 되는 나머지는 다음에 받도록 그만큼 시간을 남겨 둔다
                st["got"] += gained
                past = min((datetime.now() - datetime.fromisoformat(st["income_at"])), timedelta(days=MAX_DAYS))
                st["income_at"] = (datetime.now() - past * (1 - gained / exact)).isoformat(timespec="seconds")
        elif do == "upgrade":
            if not name:
                raise P.UserError("설치한 도구의 건물만 올릴 수 있습니다")
            if key in facts["idle"]:
                raise P.UserError("한 번 써 본 뒤에 올릴 수 있습니다")
            level = _level(st, name)
            if level >= len(LEVEL_COST):
                raise P.UserError("이미 가장 높은 단계입니다")
            pay(LEVEL_COST[level])
            st["levels"][name] = level + 1
        elif do == "downgrade":
            if not name or _level(st, name) == 1:
                raise P.UserError("더 내릴 단계가 없습니다")
            st["levels"][name] -= 1
        elif do == "place":
            name, price, need, *_ = SHOP.get(type) or (None, 0, 0)
            if not name:
                raise P.UserError("알 수 없는 꾸미기입니다")
            if _rank(st, facts) < need:
                raise P.UserError(f"{name}: 마을 등급 '{RANKS[need][1]}'부터 놓을 수 있습니다")
            if len(st["decos"]) >= MAX_DECOS:
                raise P.UserError(f"꾸미기는 {MAX_DECOS}개까지 놓을 수 있습니다")
            pay(price)
            spot = _spot(st, base, zone, n)
            last = max((int(d["id"][1:]) for d in st["decos"]), default=0)
            st["decos"].append({"id": f"d{last + 1}", "type": type, **spot})
        elif do in ("move", "remove"):
            deco = next((d for d in st["decos"] if d["id"] == id), None)
            if not deco:
                raise P.UserError("이미 치운 꾸미기입니다")
            if do == "move":
                deco.update(_spot(st, base, zone, n, skip=id))
            else:
                st["decos"].remove(deco)
        elif do == "claim":
            q = next((q for q in st["quests"] if q["id"] == id), None)
            shown = q and _quest(q, facts)
            if not shown or shown["now"] < shown["goal"]:
                raise P.UserError("아직 이루어지지 않은 부탁입니다")
            gained = REWARD
            st["got"] += gained
            st["quests"].remove(q)
            if q["kind"] == "try":
                st["done"].append(q["id"])
            _refill(st, facts)
        else:
            raise P.UserError("알 수 없는 동작입니다")
        _write(st, old)
        return {"game": _view(st, facts, base), "gained": gained}
