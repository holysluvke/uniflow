import json
from datetime import datetime, timedelta
from unittest import TestCase, IsolatedAsyncioTestCase

from fastmcp import FastMCP, Client
from uniflow.priority import MOSCOW, CalendarTask, evaluate, check_conflicts, explain
from uniflow.rules_server import register

NOW = datetime(2027, 1, 3, 12, tzinfo=MOSCOW)


def task(days, title="Отчёт", **kwargs):
    return CalendarTask(title=title, deadline_at=NOW + timedelta(days=days), **kwargs)


class PriorityTests(TestCase):
    def test_thresholds(self):
        for title, urgent, soon in [("Лабораторная", 2, 7), ("Экзамен", 5, 14),
                                    ("Проект", 5, 14), ("Отчёт", 1, 3)]:
            for days, expected in [(urgent, "high"), (urgent+1, "normal"),
                                   (soon, "normal"), (soon+1, "low")]:
                row, = evaluate([task(days, title)], NOW)
                self.assertEqual(row["priority"], expected, (title, days))

    def test_same_day_and_local_midnight(self):
        for delta in (0, -0.01):
            self.assertEqual(evaluate([task(delta)], NOW)[0]["priority"], "critical")
        rows = evaluate([task(-0.01), task(2), task(4)], NOW)
        self.assertTrue(rows[1]["overload_detected"])
        row, = evaluate([CalendarTask(deadline_at="2027-01-04T22:00:00Z")], NOW)
        self.assertEqual(row["priority"], "normal")
        self.assertEqual(explain(row), "скоро · Осталось не больше 3 дн. · Начать до 04.01.2027")

    def test_overload(self):
        tasks = [task(3, task_type="laboratory"), task(4), task(5)]
        row = evaluate(tasks, NOW)[0]
        self.assertEqual(row["matched_rules"], ["soon", "overload"])
        self.assertTrue(row["overload_detected"])
        self.assertEqual(row["priority"], "high")
        self.assertEqual(row, evaluate(tasks[::-1], NOW)[-1])
        tasks[-1].status = "done"
        self.assertFalse(evaluate(tasks, NOW)[0]["overload_detected"])

    def test_conflicts(self):
        def event(title, start, end):
            return CalendarTask(title=title, event_start_at="2027-01-03T"+start,
                                event_end_at="2027-01-03T"+end)
        a = event("А", "09:00Z", "10:00Z")
        b = event("Б", "13:00+03:00", "14:00+03:00")
        c = event("В", "12:30+03:00", "13:30+03:00")
        self.assertEqual(check_conflicts([a,b,c]), [["А","В"], ["Б","В"]])
        with self.assertRaises(ValueError):
            check_conflicts([task(1)])


class PriorityServerTests(IsolatedAsyncioTestCase):
    async def test_tools(self):
        server = FastMCP("rules")
        register(server)
        async with Client(server) as client:
            result = await client.call_tool("classify", {"tasks":[{"deadline_at":"2001-01-01T12:00Z"}]})
            self.assertEqual(json.loads(result.content[0].text)[0]["priority"], "critical")
            result = await client.call_tool("react", {"student":"test","argument":"sick",
                                                      "missed_percent":30,"overdue":0})
            self.assertEqual(result.data["rule"], "truant")
