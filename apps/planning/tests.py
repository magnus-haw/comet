from datetime import date, datetime, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.timezone import now

from apps.classrooms.models import Room
from apps.people.models import Child, Household
from .projections import add_months, kindergarten_year, build_kindergarten_cohorts, child_planning_detail
from .dashboard_logic import build_dashboard_data, build_global_stats, get_center_occupancy_projections
from .dashboard_logic import build_monthly_occupancy
from .models import MoveUpPlan, Placement


class PlanningRegressionTests(TestCase):
    def setUp(self):
        self.today = now().date()
        self.household = Household.objects.create(name="Test Household")
        self.room_a = Room.objects.create(
            name="Room A", capacity=10, min_age_months=0, max_age_months=36, department="IN"
        )
        self.room_b = Room.objects.create(
            name="Room B", capacity=10, min_age_months=18, max_age_months=60, department="TL"
        )
        self.child = Child.objects.create(
            household=self.household,
            first_name="Test",
            last_name="Child",
            birth_date=add_months(self.today, -24),
        )
        self.user = get_user_model().objects.create_user(username="tester", password="testpass")
        self.client.force_login(self.user)

    def test_future_enrollment_not_counted_today_but_counted_in_projection(self):
        Placement.objects.create(
            child=self.child,
            room=self.room_a,
            start_date=self.today + timedelta(days=20),
        )

        stats = build_global_stats()
        room_data = build_dashboard_data(room_ids=[self.room_a.id])[0]
        projections = get_center_occupancy_projections()

        self.assertEqual(stats["total_children"], 0)
        self.assertEqual(room_data["occupancy"], 0)
        self.assertEqual(projections["plus_30"]["children"], 1)

    def test_implemented_move_uses_planned_date_for_placement_history(self):
        source = Placement.objects.create(
            child=self.child,
            room=self.room_a,
            start_date=self.today - timedelta(days=60),
        )
        effective_date = self.today - timedelta(days=1)
        plan = MoveUpPlan.objects.create(
            child=self.child,
            current_room=self.room_a,
            target_room=self.room_b,
            planned_date=effective_date,
            exit_type="moveup",
            status="planned",
        )

        response = self.client.post(reverse("implement-moveup", args=[plan.id]))
        self.assertEqual(response.status_code, 200)

        source.refresh_from_db()
        plan.refresh_from_db()
        new_placement = Placement.objects.get(child=self.child, room=self.room_b)

        self.assertEqual(source.end_date, effective_date)
        self.assertEqual(new_placement.start_date, effective_date)
        self.assertEqual(plan.status, "completed")

    def test_future_dated_implemented_move_keeps_source_room_current_until_effective_date(self):
        Placement.objects.create(
            child=self.child,
            room=self.room_a,
            start_date=self.today - timedelta(days=60),
        )
        effective_date = self.today + timedelta(days=2)
        plan = MoveUpPlan.objects.create(
            child=self.child,
            current_room=self.room_a,
            target_room=self.room_b,
            planned_date=effective_date,
            exit_type="moveup",
            status="planned",
        )

        self.client.post(reverse("implement-moveup", args=[plan.id]))

        room_a_data = build_dashboard_data(room_ids=[self.room_a.id])[0]
        room_b_data = build_dashboard_data(room_ids=[self.room_b.id])[0]
        self.assertEqual(room_a_data["occupancy"], 1)
        self.assertEqual(room_b_data["occupancy"], 0)

    def test_kindergarten_cutoff(self):
        self.assertEqual(kindergarten_year(self.today.replace(year=2021, month=8, day=31)), 2026)
        self.assertEqual(kindergarten_year(self.today.replace(year=2021, month=9, day=1)), 2027)
        self.assertEqual(kindergarten_year(self.today.replace(year=2021, month=9, day=2)), 2027)

    def test_child_planning_uses_earliest_placement_as_center_enrollment_date(self):
        first_start = self.today - timedelta(days=200)
        Placement.objects.create(child=self.child, room=self.room_a, start_date=first_start, end_date=self.today - timedelta(days=30))
        Placement.objects.create(child=self.child, room=self.room_b, start_date=self.today - timedelta(days=30))

        detail = child_planning_detail(self.child)

        self.assertEqual(detail["center_enrollment_date"], first_start)
        self.assertEqual(detail["placement"].room, self.room_b)

    def test_planning_overview_route_is_available(self):
        response = self.client.get(reverse("planning-overview"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Center Planning")

    def test_child_planning_route_is_available(self):
        Placement.objects.create(child=self.child, room=self.room_a, start_date=self.today - timedelta(days=10))
        response = self.client.get(reverse("child-planning", args=[self.child.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Age milestones")

    def test_monthly_occupancy_counts_month_end_enrollment_and_leaves_future_blank(self):
        report_today = date(2026, 6, 15)
        enrolled_child = self.child
        Placement.objects.create(
            child=enrolled_child,
            room=self.room_a,
            start_date=date(2026, 5, 20),
        )
        ended_child = Child.objects.create(
            household=self.household,
            first_name="Ended",
            last_name="Enrollment",
            birth_date=date(2023, 1, 1),
        )
        Placement.objects.create(
            child=ended_child,
            room=self.room_a,
            start_date=date(2026, 5, 1),
            end_date=date(2026, 5, 30),
        )
        future_child = Child.objects.create(
            household=self.household,
            first_name="Future",
            last_name="Enrollment",
            birth_date=date(2023, 2, 1),
        )
        Placement.objects.create(
            child=future_child,
            room=self.room_b,
            start_date=date(2026, 6, 20),
        )

        report_datetime = timezone.make_aware(datetime(2026, 6, 15, 12))
        with patch("apps.planning.dashboard_logic.now", return_value=report_datetime), patch(
            "apps.classrooms.models.now", return_value=report_datetime
        ):
            report = build_monthly_occupancy()

        year = next(section for section in report if section["year"] == 2026)
        departments = {row["code"]: row for row in year["departments"]}
        totals = year["totals"]

        self.assertEqual(departments["IN"]["months"][4]["children"], 1)
        self.assertEqual(departments["IN"]["months"][4]["percent"], 10.0)
        self.assertEqual(departments["TL"]["months"][5]["children"], 1)
        self.assertEqual(departments["TL"]["months"][5]["projected"], True)
        self.assertEqual(totals[4]["children"], 1)
        self.assertEqual(totals[4]["percent"], 5.0)
        self.assertEqual(totals[5]["children"], 2)
        self.assertEqual(totals[5]["percent"], 10.0)
        self.assertIsNone(departments["IN"]["months"][6]["percent"])
        self.assertIsNone(totals[6]["percent"])

    def test_monthly_occupancy_zero_capacity_is_not_divided(self):
        zero_capacity_room = Room.objects.create(
            name="Zero Capacity",
            capacity=0,
            min_age_months=0,
            max_age_months=12,
            department="TR",
        )
        Placement.objects.create(
            child=self.child,
            room=zero_capacity_room,
            start_date=date(2020, 1, 1),
        )

        report = build_monthly_occupancy()
        current_year = next(section for section in report if section["year"] == self.today.year)
        transition = next(row for row in current_year["departments"] if row["code"] == "TR")

        self.assertIsNone(transition["months"][self.today.month - 1]["percent"])

    def test_monthly_occupancy_route_is_available(self):
        Placement.objects.create(child=self.child, room=self.room_a, start_date=self.today)

        response = self.client.get(reverse("planning-occupancy"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Monthly Occupancy")
