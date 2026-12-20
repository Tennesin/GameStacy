"""Самопроверка ядра опроса. Запуск из корня проекта:  python -m games.poll.selftest"""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .logic import (
    Candidate, check_vote, chunk_lines, each_votes, has_next, has_prev, merge_participants, page_slice,
    parse_duration, percent_text, plural_votes, selectable, sort_candidates, summary, winners_of,
)
from .models import PollFormatError, PollScript, parse_participants
from .rules import POLL_MAX_CANDIDATES

TZ = ZoneInfo("Asia/Tashkent")
NOW = datetime(2030, 1, 1, 12, 0, tzinfo=TZ)
U1, U2, U3 = 100000000000000001, 100000000000000002, 100000000000000003
R1 = 200000000000000001

def test_participants():
    assert parse_participants(f"{U1} role:{R1}, {U2};{U1}\n{U3}") == ([U1, U2, U3], [R1], None)
    assert parse_participants(f"ROLE:{R1} r:{R1} роль:{R1}")[:2] == ([], [R1])
    assert parse_participants("")[:2] == ([], [])
    for bad in ("abc", "123", f"role:12", f"{U1}x", "role:"):
        assert parse_participants(bad)[2] is not None, bad
    print("список участников: OK")

def test_script():
    s = PollScript("best", "Лучший игрок", "Кто лучший?", True, [U1, U2], [R1])
    assert s.validate() == []
    assert PollScript.from_json(s.to_json()).to_dict() == s.to_dict()
    assert PollScript.from_json(s.to_json()).participants_text() == f"{U1} {U2} role:{R1}"
    assert PollScript.from_dict({**s.to_dict(), "anonymous": "No"}).anonymous is False
    assert PollScript.from_dict({**s.to_dict(), "anonymous": "Yes"}).anonymous is True
    for field_, value in (("script", ""), ("script", "a b"), ("script", "list"), ("script", "x" * 33),
                          ("title", ""), ("title", "x" * 61), ("text", ""), ("text", "x" * 1001)):
        d = s.to_dict()
        d[field_] = value
        assert PollScript.from_dict(d).validate(), (field_, value)
    d = s.to_dict()
    d["users"], d["roles"] = [], []
    assert PollScript.from_dict(d).validate()
    d = s.to_dict()
    d["users"] = [5]
    assert PollScript.from_dict(d).validate()                          # не похоже на ID Discord
    d["users"] = [10 ** 16 + i for i in range(POLL_MAX_CANDIDATES + 1)]
    assert PollScript.from_dict(d).validate()                          # больше предела
    assert PollScript.from_dict(s.to_dict()).validate_fields() == []
    for bad in ("не json", "[]", '{"format": 99}', '{"format": 1, "users": 5}',
                '{"format": 1, "users": ["abc"]}'):
        try:
            PollScript.from_json(bad)
            raise AssertionError(bad)
        except PollFormatError:
            pass
    print("сценарий: OK")

def test_duration():
    for key, seconds in (("1m", 60), ("1h", 3600), ("6H", 21600), ("1d", 86400), ("3d", 259200), ("7d", 604800)):
        end, err = parse_duration(key, NOW, TZ)
        assert err is None and end == NOW.astimezone(timezone.utc) + timedelta(seconds=seconds), key
    end, err = parse_duration("25.01.2030   18:30", NOW, TZ)           # лишние пробелы допустимы
    assert err is None and end.astimezone(TZ) == datetime(2030, 1, 25, 18, 30, tzinfo=TZ)
    assert end.tzinfo == timezone.utc
    assert parse_duration("01.01.2030 12:00", NOW, TZ)[1]              # сейчас
    assert parse_duration("01.01.2030 12:00", NOW, TZ)[0] is None
    assert parse_duration("01.01.2030 12:01", NOW, TZ)[1] is None      # ровно через минуту
    assert parse_duration("31.12.2029 10:00", NOW, TZ)[1]              # в прошлом
    assert parse_duration("01.02.2030 12:00", NOW, TZ)[1] is None      # 31 сутки
    assert parse_duration("01.02.2030 12:01", NOW, TZ)[1]              # дальше лимита
    for bad in ("", "2d", "завтра", "25-01-2030 18:30", "32.01.2030 10:00", "25.01.2030"):
        assert parse_duration(bad, NOW, TZ)[1], bad
    print("срок: OK")

def test_candidates():
    a, b, c = Candidate(3, "борис"), Candidate(1, "Анна"), Candidate(2, "Анна")
    assert [x.uid for x in sort_candidates([a, b, c])] == [1, 2, 3]
    assert [x.uid for x in selectable([a, b, c], 1)] == [3, 2]
    assert merge_participants([U1, U2], [R1], {R1: [U2, U3, 5]}, bot_ids={5}) == [U1, U2, U3]
    assert merge_participants([], [R1], {}) == []
    items = list(range(14))
    assert page_slice(items, 0) == (items[:6], 0, 3)
    assert page_slice(items, 2) == (items[12:], 2, 3)
    assert page_slice(items, 99)[1] == 2 and page_slice(items, -5)[1] == 0
    assert page_slice([], 3) == ([], 0, 1)
    assert not has_prev(0) and has_prev(1) and has_next(0, 3) and not has_next(2, 3)
    print("кандидаты и листание: OK")

def test_vote():
    ids = {1, 2, 3}
    assert check_vote(1, 2, ids, False) == "ok"
    assert check_vote(1, 1, ids, False) == "self"
    assert check_vote(1, 9, ids, False) == "unknown"
    assert check_vote(1, 2, ids, True) == "voted" and check_vote(1, 1, ids, True) == "voted"
    print("проверка голоса: OK")

def test_results():
    assert winners_of({}) == [] and winners_of({1: 0, 2: 0}) == []
    assert winners_of({1: 3, 2: 5, 3: 1}) == [2]
    assert winners_of({3: 4, 1: 4, 2: 1}) == [1, 3]                    # ничья: все победители
    s = summary({1: 3, 2: 5, 3: 2})
    assert s == {"total": 10, "top": 5, "winners": [2], "percent": "50%"}
    assert summary({1: 1, 2: 2})["percent"] == "66,7%"
    assert summary({1: 2, 2: 2, 3: 3})["percent"] == "42,9%"
    assert summary({}) == {"total": 0, "top": 0, "winners": [], "percent": "0%"}
    assert percent_text(0, 0) == "0%" and percent_text(1, 3) == "33,3%" and percent_text(1, 1) == "100%"
    assert [plural_votes(n) for n in (1, 2, 5, 11, 12, 21, 22, 25, 111)] == [
        "голос", "голоса", "голосов", "голосов", "голосов", "голос", "голоса", "голосов", "голосов"]
    print("итоги: OK")

def test_chunks():
    assert chunk_lines(["aaaaa", "bbbbb", "ccccc"], 11) == ["aaaaa\nbbbbb", "ccccc"]
    assert chunk_lines(["x" * 25], 10) == ["x" * 10, "x" * 10, "x" * 5]
    assert chunk_lines(["шапка", "x" * 25], 10) == ["шапка", "x" * 10, "x" * 10, "x" * 5]
    assert chunk_lines([], 10) == []
    assert [each_votes(n) for n in (1, 2, 5, 11, 21, 22)] == [
        "по 1 голосу", "по 2 голоса", "по 5 голосов", "по 11 голосов", "по 21 голосу", "по 22 голоса"]
    print("склейка строк и «по N голосов»: OK")

def main():
    test_participants()
    test_script()
    test_duration()
    test_candidates()
    test_vote()
    test_results()
    test_chunks()
    print("Все проверки пройдены.")

if __name__ == "__main__":
    main()