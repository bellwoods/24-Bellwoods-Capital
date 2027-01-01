"""API tests for the journeys app.

Tests marked @expectedFailure describe the correct behaviour for a known bug,
named in the comment above them. They pass once the bug is fixed; then remove
the decorator.
"""

import base64
import threading
import time
from types import SimpleNamespace
from unittest import expectedFailure, mock

from django.contrib.contenttypes.models import ContentType
from django.conf import settings
from django.core import mail
from django.core.cache import cache
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITransactionTestCase

from chatbot.services.clients import client as openai_client
from HappinessAppApi.test_helpers import ApiTestCase, client_for, make_journey, make_quest, make_staff, make_user
from journeys import views
from journeys.models import (AccessibleBy, AIGeneratedUserQuest, AIOutputList, HistoricalJourney, Journey,
                             JourneyQuests, LockedQuest, Quest, SingularAIOutput, SubmittedJourney,
                             SubmittedJourneyQuests, SubmittedQuest, convert_label_to_type_key,
                             get_all_quest_types)
from questdata.models import QuestCompletion, SubmittedQuestCompletion
from users.models import Playlist_Object, User_Playlist_Object, UserMeta


def make_submitted_quest(owner, name="My quest", **fields):
    defaults = dict(description=f"{name} description", email=owner.email, user_name=owner.username,
                    created_by=owner, difficulty=2)
    defaults.update(fields)
    return SubmittedQuest.objects.create(name=name, **defaults)


def make_submitted_journey(owner, name="My journey", quests=(), **fields):
    defaults = dict(description=f"{name} description", email=owner.email, user_name=owner.username,
                    created_by=owner)
    defaults.update(fields)
    journey = SubmittedJourney.objects.create(name=name, **defaults)
    for order, quest in enumerate(quests):
        journey.quests.add(quest)
        SubmittedJourneyQuests.objects.create(journey=journey, quest=quest, order=order)
    return journey


class HelperFunctionTests(ApiTestCase):

    def test_convert_label_to_type_key(self):
        self.assertEqual(convert_label_to_type_key("Mindfulness"), "MF")
        with self.assertRaises(ValueError):
            convert_label_to_type_key("Not a type")

    def test_selectable_types_leave_out_builtin_and_default(self):
        types = get_all_quest_types()
        self.assertIn("Adventure", types)
        self.assertNotIn("Builtin", types)
        self.assertNotIn("Default", types)

    def test_generate_content_string(self):
        self.assertEqual(views.generate_content_string(["a", "b"]), "\n\na\n\nb\n\n")
        self.assertEqual(views.generate_content_string([]), "\n\n")

    def test_journey_ids_are_unique_across_journey_types(self):
        journey = make_journey()
        submitted = make_submitted_journey(make_user())
        self.assertNotEqual(journey.id, submitted.id)
        # Saving again keeps the id
        journey.save()
        self.assertEqual(Journey.objects.get(pk=journey.id).name, journey.name)

    def test_model_str(self):
        self.assertEqual(str(make_quest("Walk")), "Walk")
        self.assertEqual(str(make_journey("Calm")), "Calm")
        self.assertEqual(str(make_submitted_quest(make_user(), "Mine")), "Mine")

    def test_history_rejects_other_content_types(self):
        from django.core.exceptions import ValidationError as DjangoValidationError
        from rest_framework.exceptions import ValidationError
        user = make_user()
        history = HistoricalJourney(user=user, content_type=ContentType.objects.get_for_model(Quest), journey_id=1)
        with self.assertRaises((ValidationError, DjangoValidationError)):
            history.save()


class JourneyListTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.quest = make_quest("Breathe")
        self.journey = make_journey("Calm", quests=[self.quest])
        self.user = make_user()

    def test_anyone_can_list_journeys_with_their_quests(self):
        response = client_for().get(reverse("api-journeys"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        journey = response.data[0]
        self.assertEqual(journey["name"], "Calm")
        self.assertEqual([q["name"] for q in journey["quests"]], ["Breathe"])
        self.assertFalse(journey["is_favourite"])
        self.assertFalse(journey["is_user_journey"])

    def test_favourite_flag_is_per_user(self):
        HistoricalJourney.objects.create(user=self.user, journey_id=self.journey.id, favourite=True,
                                         content_type=ContentType.objects.get_for_model(Journey))
        self.assertTrue(client_for(self.user).get(reverse("api-journeys")).data[0]["is_favourite"])
        self.assertFalse(client_for(make_user("bob")).get(reverse("api-journeys")).data[0]["is_favourite"])

    def test_list_failure_returns_error_message(self):
        with mock.patch.object(views.Journey.objects, "all", side_effect=RuntimeError("db down")):
            response = client_for().get(reverse("api-journeys"))
        self.assertEqual(response.data, {"error": "We couldn't load journeys because the service is temporarily unavailable. Please try again later."})

    def test_create_journey(self):
        staff = make_user("admin")
        staff.is_staff = True
        staff.save()
        response = client_for(staff).post(reverse("api-journeys"), {
            "name": "New", "description": "Desc", "quests": [self.quest.id], "tags": ["calm"],
        }, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(Journey.objects.get(name="New").tags.names()), ["calm"])

    # Bug #37: Journey.quests uses a custom through table, so DRF makes it read-only and the
    # quests sent with a new journey are silently dropped
    @expectedFailure
    def test_create_journey_with_quests(self):
        staff = make_user("admin")
        staff.is_staff = True
        staff.save()
        client_for(staff).post(reverse("api-journeys"), {
            "name": "New", "description": "Desc", "quests": [self.quest.id], "tags": ["calm"],
        }, format="json")
        self.assertEqual(list(Journey.objects.get(name="New").quests.all()), [self.quest])

    # Bug #37: POST /api/journeys/ with invalid data saves nothing but still returns 200
    def test_create_journey_with_invalid_data_returns_400(self):
        response = client_for(make_staff()).post(reverse("api-journeys"), {"description": "no name"}, format="json")
        self.assertEqual(response.status_code, 400)

    # Bug #37: tags are required, so creating a journey without them silently fails
    def test_create_journey_without_tags(self):
        client_for(make_staff()).post(reverse("api-journeys"), {"name": "No tags", "description": "Desc"},
                                   format="json")
        self.assertTrue(Journey.objects.filter(name="No tags").exists())

    def test_anonymous_cannot_create_journey(self):
        response = client_for().post(reverse("api-journeys"), {
            "name": "Spam", "description": "Desc", "tags": ["x"]}, format="json")
        self.assertIn(response.status_code, (401, 403))
        self.assertFalse(Journey.objects.filter(name="Spam").exists())

    def test_non_staff_cannot_create_journey(self):
        response = client_for(self.user).post(reverse("api-journeys"), {
            "name": "Spam", "description": "Desc", "tags": ["x"]}, format="json")
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Journey.objects.filter(name="Spam").exists())


class JourneyDetailTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.quests = [make_quest("One"), make_quest("Two")]
        self.journey = make_journey("Calm", quests=self.quests)
        self.staff = make_user("admin")
        self.staff.is_staff = True
        self.staff.save()

    def test_get_journey_includes_quests(self):
        response = client_for().get(reverse("api-journey", args=[self.journey.id]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual([q["name"] for q in response.data["quests"]], ["One", "Two"])

    def test_update_journey(self):
        response = client_for(self.staff).put(reverse("api-journey", args=[self.journey.id]), {
            "name": "Renamed", "description": "New", "quests": [q.id for q in self.quests], "tags": ["calm"],
        }, format="json")
        self.assertEqual(response.status_code, 200)
        self.journey.refresh_from_db()
        self.assertEqual(self.journey.name, "Renamed")

    def test_delete_journey(self):
        response = client_for(self.staff).delete(reverse("api-journey", args=[self.journey.id]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["name"], "Calm")
        self.assertFalse(Journey.objects.filter(id=self.journey.id).exists())
        # The quests themselves are kept
        self.assertEqual(Quest.objects.filter(id__in=[q.id for q in self.quests]).count(), 2)

    # Bug #122: a missing journey raises DoesNotExist (500) instead of returning 404
    def test_missing_journey_returns_404(self):
        client = client_for()
        # Django's test client otherwise re-raises the view exception instead of exposing its response.
        client.raise_request_exception = False
        self.assertEqual(client.get(reverse("api-journey", args=[999999])).status_code, 404)

    # Bug #37: an invalid update saves nothing but still returns 200
    def test_invalid_update_returns_400(self):
        response = client_for(self.staff).put(reverse("api-journey", args=[self.journey.id]),
                                              {"name": "Renamed"}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_anonymous_cannot_delete_journey(self):
        response = client_for().delete(reverse("api-journey", args=[self.journey.id]))
        self.assertIn(response.status_code, (401, 403))
        self.assertTrue(Journey.objects.filter(id=self.journey.id).exists())

    def test_non_staff_cannot_delete_journey(self):
        client_for(make_user("bob")).delete(reverse("api-journey", args=[self.journey.id]))
        self.assertTrue(Journey.objects.filter(id=self.journey.id).exists())


class JourneyQuestsTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.quest = make_quest("One")
        self.journey = make_journey("Calm", quests=[self.quest])
        self.staff = make_user("admin")
        self.staff.is_staff = True
        self.staff.save()

    def test_list_quests_in_journey(self):
        response = client_for().get(reverse("api-quests", args=[self.journey.id]))
        self.assertEqual([q["name"] for q in response.data], ["One"])

    def test_create_quest(self):
        response = client_for(self.staff).post(reverse("api-quests", args=[self.journey.id]),
                                               {"name": "Two", "description": "Desc"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["name"], "Two")
        self.assertTrue(Quest.objects.filter(name="Two").exists())

    # Bug #37: the new quest is created but never added to the journey
    @expectedFailure
    def test_created_quest_is_added_to_journey(self):
        client_for(self.staff).post(reverse("api-quests", args=[self.journey.id]),
                                    {"name": "Two", "description": "Desc"}, format="json")
        self.assertEqual([q.name for q in self.journey.quests.order_by("journeyquests__order")], ["One", "Two"])

    # Bug #122: a missing field raises KeyError (500) instead of returning 400
    def test_create_quest_without_name_returns_400(self):
        response = client_for(self.staff).post(reverse("api-quests", args=[self.journey.id]),
                                               {"description": "Desc"}, format="json")
        self.assertEqual(response.status_code, 400)

    # Bug #37: re_order calls .filter on serializer data, so it always crashes
    def test_reorder_quests(self):
        second = make_quest("Two")
        JourneyQuests.objects.create(journey=self.journey, quest=second, order=2)
        response = client_for(self.staff).post(
            reverse("api-re-order", args=[self.journey.id]),
            {"ids": f"{second.id},{self.quest.id}"}, format="json",
        )
        self.assertEqual(response.status_code, 302)
        order = JourneyQuests.objects.filter(journey=self.journey).order_by("order")
        self.assertEqual([jq.quest for jq in order], [second, self.quest])

    # Bug #123: Reordering built-in journeys requires staff, and the endpoint only accepts POST.
    def test_reorder_builtin_journey_requires_staff_and_post(self):
        url = reverse("api-re-order", args=[self.journey.id])
        self.assertEqual(client_for().post(url, {"ids": str(self.quest.id)}, format="json").status_code, 401)
        self.assertEqual(
            client_for(make_user("bob")).post(
                url, {"ids": str(self.quest.id)}, format="json",
            ).status_code,
            403,
        )
        self.assertEqual(
            client_for(self.staff).get(url, {"ids": str(self.quest.id)}).status_code,
            405,
        )

    # Bug #123: A user-created journey can be reordered by its owner or by staff only.
    def test_reorder_submitted_journey_requires_owner_or_staff(self):
        owner = make_user("owner")
        first = make_quest("First")
        second = make_quest("Second")
        journey = make_submitted_journey(owner, "Personal", quests=[first, second])
        url = reverse("api-re-order-submitted", args=[journey.id])
        payload = {"ids": f"{second.id},{first.id}"}

        self.assertEqual(client_for(owner).post(url, payload, format="json").status_code, 200)
        self.assertEqual(
            list(SubmittedJourneyQuests.objects.filter(journey=journey)
                 .order_by("order").values_list("quest_id", flat=True)),
            [second.id, first.id],
        )

        response = client_for(make_user("other")).post(url, payload, format="json")
        self.assertEqual(response.status_code, 403)
        response = client_for(self.staff).post(url, {"ids": f"{first.id},{second.id}"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(SubmittedJourneyQuests.objects.filter(journey=journey)
                 .order_by("order").values_list("quest_id", flat=True)),
            [first.id, second.id],
        )

    # Bug #123: Overlapping journey IDs must not cause built-in reorders to target submitted journeys.
    def test_reorder_builtin_journey_with_overlapping_submitted_id(self):
        builtin_second = make_quest("Built-in second")
        JourneyQuests.objects.create(journey=self.journey, quest=builtin_second, order=2)

        owner = make_user("owner")
        submitted_first = make_quest("Submitted first")
        submitted_second = make_quest("Submitted second")
        submitted = make_submitted_journey(
            owner,
            "Personal",
            quests=[submitted_first, submitted_second],
            id=self.journey.id,
        )
        self.assertEqual(submitted.id, self.journey.id)

        response = client_for(self.staff).post(
            reverse("api-re-order", args=[self.journey.id]),
            {"ids": f"{builtin_second.id},{self.quest.id}"},
            format="json",
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            list(JourneyQuests.objects.filter(journey=self.journey)
                 .order_by("order").values_list("quest_id", flat=True)),
            [builtin_second.id, self.quest.id],
        )
        self.assertEqual(
            list(SubmittedJourneyQuests.objects.filter(journey=submitted)
                 .order_by("order").values_list("quest_id", flat=True)),
            [submitted_first.id, submitted_second.id],
        )

    # Bug #122: Invalid reorder query values return 400 and leave the order unchanged.
    def test_reorder_rejects_invalid_ids(self):
        second = make_quest("Two")
        outside = make_quest("Outside")
        JourneyQuests.objects.create(journey=self.journey, quest=second, order=2)
        initial_order = list(
            JourneyQuests.objects.filter(journey=self.journey)
            .order_by("order").values_list("quest_id", flat=True)
        )
        invalid_ids = (
            None,
            "",
            "not-an-id",
            f"{self.quest.id},invalid",
            f"{self.quest.id},{self.quest.id}",
            str(outside.id),
            "1 OR 1=1",
        )

        for ids in invalid_ids:
            with self.subTest(ids=ids):
                client = client_for(self.staff)
                client.raise_request_exception = False
                data = {} if ids is None else {"ids": ids}
                response = client.post(
                    reverse("api-re-order", args=[self.journey.id]),
                    data, format="json",
                )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    list(JourneyQuests.objects.filter(journey=self.journey)
                         .order_by("order").values_list("quest_id", flat=True)),
                    initial_order,
                )


class QuestDetailTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.quest = make_quest("One")
        self.staff = make_user("admin")
        self.staff.is_staff = True
        self.staff.save()

    def test_get_quest(self):
        response = client_for().get(reverse("api-quest", kwargs={"qid": self.quest.id}))
        self.assertEqual(response.data["name"], "One")

    def test_update_quest(self):
        response = client_for(self.staff).put(reverse("api-quest", kwargs={"qid": self.quest.id}), {
            "name": "Renamed", "description": "New", "tags": ["calm"]}, format="json")
        self.assertEqual(response.status_code, 200)
        self.quest.refresh_from_db()
        self.assertEqual(self.quest.name, "Renamed")

    # Bug #122: An update missing required fields should return 400, not save a partial object.
    def test_invalid_update_returns_400(self):
        response = client_for(self.staff).put(reverse("api-quest", kwargs={"qid": self.quest.id}),
                                              {"description": "New"}, format="json")
        self.assertEqual(response.status_code, 400)

    # Bug #37: QuestSerializer is missing the TaggitSerializer mixin, so tags sent when editing
    # a quest are never saved
    @expectedFailure
    def test_update_quest_tags(self):
        client_for(self.staff).put(reverse("api-quest", kwargs={"qid": self.quest.id}), {
            "name": "Renamed", "description": "New", "tags": ["calm"]}, format="json")
        self.assertEqual(list(self.quest.tags.names()), ["calm"])

    def test_delete_quest(self):
        response = client_for(self.staff).delete(reverse("api-quest", kwargs={"qid": self.quest.id}))
        self.assertEqual(response.data["name"], "One")
        self.assertFalse(Quest.objects.filter(id=self.quest.id).exists())

    # Bug #122: a missing quest raises DoesNotExist (500) instead of returning 404
    def test_missing_quest_returns_404(self):
        client = client_for()
        # Django's test client otherwise re-raises the view exception instead of exposing its response.
        client.raise_request_exception = False
        self.assertEqual(client.get(reverse("api-quest", kwargs={"qid": 999999})).status_code, 404)

    def test_anonymous_cannot_delete_quest(self):
        response = client_for().delete(reverse("api-quest", kwargs={"qid": self.quest.id}))
        self.assertIn(response.status_code, (401, 403))
        self.assertTrue(Quest.objects.filter(id=self.quest.id).exists())


class FeaturedQuestTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.easy = make_quest("Easy walk", difficulty=1, estimated_time=5, type="MV")
        self.hard = make_quest("Hard run", difficulty=8, estimated_time=60, type="MV")
        self.calm = make_quest("Calm breath", difficulty=3, estimated_time=10, type="MF")

    def featured(self, **params):
        response = client_for(self.user).get(reverse("api-get-featured-quests"), params)
        self.assertEqual(response.status_code, 200)
        return {q["name"]: q for q in response.data}

    def test_requires_login(self):
        self.assertEqual(client_for().get(reverse("api-get-featured-quests")).status_code, 401)

    def test_returns_all_quests_without_filters(self):
        quests = self.featured()
        self.assertEqual(set(quests), {"Easy walk", "Hard run", "Calm breath"})
        self.assertFalse(any(q["is_user_quest"] for q in quests.values()))

    def test_filters(self):
        self.assertEqual(set(self.featured(min_difficulty=3)), {"Hard run", "Calm breath"})
        self.assertEqual(set(self.featured(max_difficulty=3)), {"Easy walk", "Calm breath"})
        self.assertEqual(set(self.featured(min_estimated_time=10)), {"Hard run", "Calm breath"})
        self.assertEqual(set(self.featured(max_estimated_time=10)), {"Easy walk", "Calm breath"})
        self.assertEqual(set(self.featured(name_contains="WALK")), {"Easy walk"})
        self.assertEqual(set(self.featured(desc_contains="breath desc")), {"Calm breath"})
        self.assertEqual(set(self.featured(min_difficulty=2, max_difficulty=5)), {"Calm breath"})

    # Bug #122: Filter boundaries are accepted and zero-minute values are not ignored.
    def test_filter_boundary_values(self):
        make_quest("Zero time", difficulty=10, estimated_time=0)
        self.assertEqual(
            set(self.featured(min_difficulty=1, max_difficulty=10)),
            {"Easy walk", "Hard run", "Calm breath", "Zero time"},
        )
        self.assertEqual(set(self.featured(max_estimated_time=0)), {"Zero time"})
        self.assertEqual(set(self.featured(min_estimated_time=0)), {
            "Easy walk", "Hard run", "Calm breath", "Zero time"
        })
        self.assertEqual(self.featured(name_contains="x" * 100), {})
        self.assertEqual(self.featured(desc_contains="x" * 100), {})

    # Bug #122: Invalid filter input should be reported as a client error.
    def test_invalid_filter_values_return_400(self):
        invalid_filters = (
            {"min_difficulty": "lots"},
            {"min_difficulty": 0},
            {"max_difficulty": 11},
            {"min_estimated_time": -1},
            {"min_difficulty": 8, "max_difficulty": 3},
            {"min_estimated_time": 30, "max_estimated_time": 10},
            {"quest_types": "not-a-quest-type"},
            {"name_contains": "x" * 101},
            {"desc_contains": "x" * 101},
        )
        for params in invalid_filters:
            with self.subTest(params=params):
                response = client_for(self.user).get(reverse("api-get-featured-quests"), params)
                self.assertEqual(response.status_code, 400)

    # Bug #122: SQL metacharacters in text filters are treated as literal search text.
    def test_sql_metacharacters_in_text_filter_do_not_change_query(self):
        self.assertEqual(self.featured(name_contains="' OR 1=1 --"), {})

    def test_no_matches(self):
        self.assertEqual(self.featured(name_contains="nothing like this"), {})

    def test_playlist_flag(self):
        Playlist_Object.objects.create(user=self.user, quest=self.easy, time_added=timezone.now())
        quests = self.featured()
        self.assertTrue(quests["Easy walk"]["is_playlist"])
        self.assertFalse(quests["Hard run"]["is_playlist"])

    # Bug #122: the form gives type keys ("MV") but the view looks them up as
    # labels ("Movement"), so any quest_types filter raises ValueError (500)
    def test_filter_by_quest_type(self):
        self.assertEqual(set(self.featured(quest_types=["MV"])), {"Easy walk", "Hard run"})

    # #129: Quest and SubmittedQuest ids used to be compared as if they were the
    # same table, so a user quest in the playlist marked the builtin quest with the same id
    def test_user_quest_in_playlist_does_not_mark_builtin_quest(self):
        mine = make_submitted_quest(self.user, id=self.easy.id)
        User_Playlist_Object.objects.create(user=self.user, quest=mine, time_added=timezone.now())
        self.assertFalse(self.featured()["Easy walk"]["is_playlist"])


class UserQuestListTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.private = make_submitted_quest(self.user, "Private")
        self.shared = make_submitted_quest(self.user, "Shared", is_shared=True)
        make_submitted_quest(make_user("bob"), "Not mine")

    def test_user_quests_are_own_unshared_quests(self):
        response = client_for(self.user).get(reverse("get-user-quests"))
        self.assertEqual([q["name"] for q in response.data], ["Private"])
        self.assertTrue(response.data[0]["is_user_quest"])
        self.assertFalse(response.data[0]["is_playlist"])

    def test_user_quests_playlist_flag(self):
        User_Playlist_Object.objects.create(user=self.user, quest=self.private, time_added=timezone.now())
        self.assertTrue(client_for(self.user).get(reverse("get-user-quests")).data[0]["is_playlist"])

    # #129: the same mix-up the other way round: a builtin quest in the playlist used to
    # mark the user's own quest with the same id
    def test_builtin_quest_in_playlist_does_not_mark_user_quest(self):
        builtin = make_quest("Builtin", id=self.private.id)
        Playlist_Object.objects.create(user=self.user, quest=builtin, time_added=timezone.now())
        self.assertFalse(client_for(self.user).get(reverse("get-user-quests")).data[0]["is_playlist"])

    def test_user_quests_empty(self):
        self.assertEqual(client_for(make_user("carol")).get(reverse("get-user-quests")).data, [])

    def test_shared_quests_are_own_shared_quests(self):
        User_Playlist_Object.objects.create(user=self.user, quest=self.shared, time_added=timezone.now())
        response = client_for(self.user).get(reverse("shared-quests"))
        self.assertEqual([q["name"] for q in response.data], ["Shared"])
        self.assertTrue(response.data[0]["is_shared"])
        self.assertTrue(response.data[0]["is_playlist"])

    def test_requires_login(self):
        self.assertEqual(client_for().get(reverse("get-user-quests")).status_code, 401)
        self.assertEqual(client_for().get(reverse("shared-quests")).status_code, 401)


class FavouriteJourneyTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.journey = make_journey("Calm")
        self.submitted = make_submitted_journey(self.user, "Mine")
        self.journey_type = ContentType.objects.get_for_model(Journey)
        self.submitted_type = ContentType.objects.get_for_model(SubmittedJourney)

    def post(self, name, jid, submitted):
        return client_for(self.user).post(reverse(name, args=[jid, submitted]))

    def test_favourite_and_unfavourite_builtin_journey(self):
        self.assertEqual(self.post("api-add-favourite-journey", self.journey.id, "false").data["success"], "Success")
        history = HistoricalJourney.objects.get(user=self.user, journey_id=self.journey.id)
        self.assertTrue(history.favourite)
        self.assertEqual(history.content_type, self.journey_type)

        response = self.post("api-remove-favourite-journey", self.journey.id, "false")
        self.assertEqual(response.data["success"], "Success")
        self.assertFalse(HistoricalJourney.objects.get(user=self.user, journey_id=self.journey.id).favourite)
        self.assertEqual(self.post("api-remove-favourite-journey", self.journey.id, "false").data["success"],
                         "Failed")

    def test_favourite_and_unfavourite_submitted_journey(self):
        self.assertEqual(self.post("api-add-favourite-journey", self.submitted.id, "True").data["success"], "Success")
        self.assertTrue(HistoricalJourney.objects.get(journey_id=self.submitted.id).favourite)
        self.assertEqual(self.post("api-remove-favourite-journey", self.submitted.id, "true").data["success"],
                         "Success")

    def test_favouriting_twice_keeps_one_record(self):
        self.post("api-add-favourite-journey", self.journey.id, "false")
        self.post("api-add-favourite-journey", self.journey.id, "false")
        self.assertEqual(HistoricalJourney.objects.filter(user=self.user).count(), 1)

    def test_unfavourite_journey_that_is_not_favourited(self):
        response = self.post("api-remove-favourite-journey", self.journey.id, "false")
        self.assertEqual(response.data["success"], "Failed")

    def test_favourite_missing_journey_fails(self):
        self.assertEqual(self.post("api-add-favourite-journey", 999999, "false").data["success"], "Failed")
        self.assertEqual(self.post("api-add-favourite-journey", 999999, "true").data["success"], "Failed")

    def test_unfavourite_error_is_reported(self):
        with mock.patch.object(views.HistoricalJourney.objects, "filter", side_effect=RuntimeError("boom")):
            response = self.post("api-remove-favourite-journey", self.journey.id, "false")
        self.assertEqual(response.data, {"success": "Failed", "error": "We couldn't remove this journey from your favourites. Refresh your favourites and try again."})

    # #128: favouriting a journey that doesn't exist used to still save a favourite record for it
    def test_favourite_missing_journey_saves_nothing(self):
        self.post("api-add-favourite-journey", 999999, "false")
        self.post("api-add-favourite-journey", 999999, "true")
        self.assertFalse(HistoricalJourney.objects.filter(journey_id=999999).exists())

    # #128: unfavouriting used to delete the whole history record, including the
    # fact that the user completed the journey
    def test_unfavourite_keeps_completion_history(self):
        HistoricalJourney.objects.create(user=self.user, journey_id=self.journey.id, content_type=self.journey_type,
                                         favourite=True, completed=True)
        self.post("api-remove-favourite-journey", self.journey.id, "false")
        self.assertTrue(HistoricalJourney.objects.get(journey_id=self.journey.id).completed)

    def test_get_favourite_journeys(self):
        HistoricalJourney.objects.create(user=self.user, journey_id=self.journey.id, content_type=self.journey_type,
                                         favourite=True)
        HistoricalJourney.objects.create(user=self.user, journey_id=self.submitted.id,
                                         content_type=self.submitted_type, favourite=True)
        HistoricalJourney.objects.create(user=make_user("bob"), journey_id=make_journey("Other").id,
                                         content_type=self.journey_type, favourite=True)
        response = client_for(self.user).get(reverse("api-get-favourite-journeys"))
        flags = {j["name"]: j["is_user_journey"] for j in response.data}
        self.assertEqual(flags, {"Calm": False, "Mine": True})

    def test_get_created_journeys(self):
        other = make_submitted_journey(self.user, "Second")
        make_submitted_journey(make_user("bob"), "Not mine")
        HistoricalJourney.objects.create(user=self.user, journey_id=other.id, content_type=self.submitted_type,
                                         favourite=True)
        response = client_for(self.user).get(reverse("api-get-created-journeys"))
        flags = {j["name"]: j["is_favourite"] for j in response.data}
        self.assertEqual(flags, {"Mine": False, "Second": True})
        self.assertTrue(all(j["is_user_journey"] for j in response.data))

    def test_requires_login(self):
        self.assertEqual(client_for().get(reverse("api-get-favourite-journeys")).status_code, 401)
        self.assertEqual(client_for().post(reverse("api-add-favourite-journey", args=[1, "false"])).status_code, 401)


class LockedQuestTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user(coins=500)
        self.locked = LockedQuest.objects.create(name="Secret", description="Desc", unlock_price=300)

    def unlock(self, quest_id):
        return client_for(self.user).post(reverse("api-unlock-quest"), {"quest": quest_id}, format="json")

    def test_list_leaves_out_quests_the_user_bought(self):
        # Bought quests move to the main quest list, so the shop only lists the rest
        other = LockedQuest.objects.create(name="Other", description="Desc", unlock_price=10)
        self.user.unlocked_quests.add(other)
        response = client_for(self.user).get(reverse("api-get-locked-quests"))
        self.assertEqual({q["name"]: q["is_unlocked"] for q in response.data}, {"Secret": False})

    def test_unlock_spends_coins(self):
        response = self.unlock(self.locked.id)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.user.unlocked_quests.filter(pk=self.locked.pk).exists())
        self.assertEqual(UserMeta.objects.get(user=self.user).coins, 200)

    def test_unlock_with_exactly_enough_coins(self):
        UserMeta.objects.filter(user=self.user).update(coins=300)
        self.assertEqual(self.unlock(self.locked.id).status_code, 200)
        self.assertEqual(UserMeta.objects.get(user=self.user).coins, 0)

    def test_unlock_without_enough_coins(self):
        UserMeta.objects.filter(user=self.user).update(coins=299)
        response = self.unlock(self.locked.id)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["response"], "not enough coins")
        self.assertFalse(self.user.unlocked_quests.exists())
        self.assertEqual(UserMeta.objects.get(user=self.user).coins, 299)

    def test_unlock_missing_quest(self):
        self.assertEqual(self.unlock(999999).status_code, 400)

    def test_unlock_without_user_meta(self):
        user = make_user("nometa", with_meta=False)
        response = client_for(user).post(reverse("api-unlock-quest"), {"quest": self.locked.id}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_unlocking_twice_only_charges_once(self):
        UserMeta.objects.filter(user=self.user).update(coins=1000)
        self.assertEqual(self.unlock(self.locked.id).status_code, 200)
        response = self.unlock(self.locked.id)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["response"], "quest already unlocked")
        self.assertEqual(self.user.unlocked_quests.count(), 1)
        self.assertEqual(UserMeta.objects.get(user=self.user).coins, 700)

    def test_requires_login(self):
        self.assertEqual(client_for().get(reverse("api-get-locked-quests")).status_code, 401)
        self.assertEqual(client_for().post(reverse("api-unlock-quest"), {"quest": 1}).status_code, 401)


def wait_for_mail(count=1, timeout=2):
    """ The team is emailed about public submissions in a background thread (#202), so wait
    for the email instead of reading mail.outbox as soon as the request returns. """
    deadline = time.monotonic() + timeout
    while len(mail.outbox) < count and time.monotonic() < deadline:
        time.sleep(0.01)


class CreateUserQuestTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()

    def create(self, **fields):
        data = {"name": "Mine", "description": "Desc", "email": self.user.email, "user_name": self.user.username,
                "accessibleBy": AccessibleBy.PRIVATE, "difficulty": 3}
        data.update(fields)
        return client_for(self.user).post(reverse("api-new-quest"), data, format="json")

    def test_create_private_quest(self):
        response = self.create()
        self.assertEqual(response.status_code, 201)
        quest = SubmittedQuest.objects.get(name="Mine")
        self.assertEqual(quest.created_by, self.user)
        self.assertEqual(quest.access, AccessibleBy.PRIVATE)
        self.assertEqual(quest.type, "DF")
        self.assertFalse(quest.for_main)
        self.assertEqual(len(mail.outbox), 0)

    def test_create_quest_with_type(self):
        self.create(type="Mindfulness")
        self.assertEqual(SubmittedQuest.objects.get(name="Mine").type, "MF")

    def test_public_quest_emails_the_team(self):
        self.create(accessibleBy=AccessibleBy.EVERYONE)
        wait_for_mail()
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].subject, "New User Submitted Quest!")
        self.assertIn("Mine", mail.outbox[0].body)

    def test_missing_required_field(self):
        response = self.create(name="")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(SubmittedQuest.objects.exists())

    def test_requires_login(self):
        self.assertEqual(client_for().post(reverse("api-new-quest"), {}).status_code, 401)

    # Known bug: a missing accessibleBy raises TypeError (500) instead of returning 400
    @expectedFailure
    def test_missing_access_returns_400(self):
        data = {"name": "Mine", "description": "Desc", "email": "a@example.invalid", "user_name": "alice"}
        self.assertEqual(client_for(self.user).post(reverse("api-new-quest"), data, format="json").status_code, 400)

    # Known bug: an unknown type label raises ValueError (500) instead of returning 400
    @expectedFailure
    def test_unknown_type_returns_400(self):
        self.assertEqual(self.create(type="Nonsense").status_code, 400)

    def test_quest_owner_comes_from_login(self):
        make_user("bob")
        self.create(user_name="bob")
        self.assertEqual(SubmittedQuest.objects.get(name="Mine").user_name, self.user.username)

    def test_cannot_create_an_approved_quest(self):
        self.assertEqual(self.create(approved=True).status_code, 403)
        self.assertFalse(SubmittedQuest.objects.exists())

    def test_cannot_create_a_quest_for_main(self):
        self.assertEqual(self.create(for_main="true").status_code, 403)
        self.assertFalse(SubmittedQuest.objects.exists())

    # The app sends for_main="" in a multipart form with every new quest. That used to be
    # rejected as "Only staff can approve", so no regular user could create a quest
    def test_create_quest_the_way_the_app_sends_it(self):
        data = {"name": "Mine", "description": "description", "email": self.user.email,
                "user_name": self.user.username, "accessibleBy": AccessibleBy.PRIVATE, "difficulty": 3,
                "for_main": "", "isUserQuest": "true"}
        response = client_for(self.user).post(reverse("api-new-quest"), data, format="multipart")
        self.assertEqual(response.status_code, 201)
        quest = SubmittedQuest.objects.get(name="Mine")
        self.assertFalse(quest.for_main)
        self.assertFalse(quest.approved)

    def test_false_staff_only_fields_are_allowed(self):
        self.assertEqual(self.create(approved=False, for_main=False).status_code, 201)
        self.assertFalse(SubmittedQuest.objects.get(name="Mine").approved)


class CreateUserJourneyTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.one = make_quest("One")
        self.two = make_quest("Two")

    def create(self, **fields):
        data = {"name": "Mine", "description": "Desc", "email": self.user.email, "user_name": self.user.username,
                "accessibleBy": AccessibleBy.PRIVATE, "submitted_quests": "Two,One"}
        data.update(fields)
        return client_for(self.user).post(reverse("api-submit-journeys"), data, format="json")

    def test_create_private_journey_keeps_quest_order(self):
        response = self.create()
        self.assertEqual(response.status_code, 201)
        journey = SubmittedJourney.objects.get(name="Mine")
        self.assertEqual(journey.created_by, self.user)
        order = SubmittedJourneyQuests.objects.filter(journey=journey).order_by("order")
        self.assertEqual([jq.quest for jq in order], [self.two, self.one])

    def test_journey_owner_comes_from_login(self):
        make_user("bob")
        self.create(user_name="bob", email="bob@example.invalid")
        journey = SubmittedJourney.objects.get(name="Mine")
        self.assertEqual((journey.user_name, journey.email), (self.user.username, self.user.email))

    def test_cannot_create_an_approved_journey(self):
        self.assertEqual(self.create(approved=True).status_code, 403)
        self.assertFalse(SubmittedJourney.objects.exists())

    # Creating is relaxed: a new submission starts unapproved, so empty or false values
    # (which older app builds send) don't block it
    def test_empty_or_false_staff_only_fields_are_allowed_when_creating(self):
        self.assertEqual(self.create(approved=False, for_main="").status_code, 201)
        self.assertFalse(SubmittedJourney.objects.get(name="Mine").approved)

    def test_unknown_quest_names_are_skipped(self):
        self.create(submitted_quests="One,Does not exist")
        journey = SubmittedJourney.objects.get(name="Mine")
        self.assertEqual(list(journey.quests.all()), [self.one])

    def test_invalid_journey(self):
        self.assertEqual(self.create(name="").status_code, 400)
        self.assertFalse(SubmittedJourney.objects.exists())

    def test_perform_create_with_invalid_serializer_saves_nothing(self):
        serializer = mock.Mock(**{"is_valid.return_value": False})
        view = views.CreateNewJourneyView()
        view.request = SimpleNamespace(data={"submitted_quests": "One", "accessibleBy": "3"}, user=self.user)
        view.perform_create(serializer)
        serializer.save.assert_not_called()

    def test_notify_new_submission_with_unknown_type(self):
        views.notify_new_submission(SimpleNamespace(), "something else", 1)
        wait_for_mail()
        self.assertEqual(mail.outbox[0].subject, "JOURNEY/QUEST SUBMISSION ERROR")

    def test_public_journey_emails_the_team(self):
        response = self.create(accessibleBy=AccessibleBy.EVERYONE)
        self.assertEqual(response.status_code, 201)
        wait_for_mail()
        self.assertEqual(mail.outbox[0].subject, "New user submitted journey!")

    # Known bug: leaving out submitted_quests raises AttributeError (500)
    @expectedFailure
    def test_journey_without_quests_returns_400(self):
        data = {"name": "Mine", "description": "Desc", "email": "a@example.invalid", "user_name": "alice",
                "accessibleBy": AccessibleBy.PRIVATE}
        response = client_for(self.user).post(reverse("api-submit-journeys"), data, format="json")
        self.assertEqual(response.status_code, 400)


class UpdateUserQuestTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.quest = make_submitted_quest(self.user)

    def test_partial_update(self):
        response = client_for(self.user).patch(reverse("api-update-user-quest", args=[self.quest.id]),
                                               {"name": "Renamed"}, format="json")
        self.assertEqual(response.status_code, 202)
        self.quest.refresh_from_db()
        self.assertEqual(self.quest.name, "Renamed")
        self.assertEqual(self.quest.difficulty, 2)

    def test_invalid_update(self):
        response = client_for(self.user).patch(reverse("api-update-user-quest", args=[self.quest.id]),
                                               {"difficulty": "hard"}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_missing_quest(self):
        self.assertEqual(client_for(self.user).patch(reverse("api-update-user-quest", args=[999999]),
                                                     {}, format="json").status_code, 404)

    def test_other_users_cannot_edit_quest(self):
        client_for().patch(reverse("api-update-user-quest", args=[self.quest.id]),
                           {"name": "Hacked", "approved": True}, format="json")
        self.quest.refresh_from_db()
        self.assertEqual(self.quest.name, "My quest")

    def test_other_logged_in_user_cannot_edit_quest(self):
        response = client_for(make_user("bob")).patch(reverse("api-update-user-quest", args=[self.quest.id]),
                                                      {"name": "Hacked"}, format="json")
        self.assertEqual(response.status_code, 403)
        self.quest.refresh_from_db()
        self.assertEqual(self.quest.name, "My quest")

    def test_owner_cannot_approve_own_quest(self):
        response = client_for(self.user).patch(reverse("api-update-user-quest", args=[self.quest.id]),
                                               {"approved": True}, format="json")
        self.assertEqual(response.status_code, 403)
        self.quest.refresh_from_db()
        self.assertFalse(self.quest.approved)

    def test_staff_can_approve_quest(self):
        response = client_for(make_staff()).patch(reverse("api-update-user-quest", args=[self.quest.id]),
                                                  {"approved": True}, format="json")
        self.assertEqual(response.status_code, 202)
        self.quest.refresh_from_db()
        self.assertTrue(self.quest.approved)

    def test_owner_cannot_move_quest_to_another_users_library(self):
        before = (self.quest.user_name, self.quest.email)
        client_for(self.user).patch(reverse("api-update-user-quest", args=[self.quest.id]),
                                    {"user_name": "bob", "email": "bob@example.invalid"}, format="json")
        self.quest.refresh_from_db()
        self.assertEqual((self.quest.user_name, self.quest.email), before)

    # Editing is strict: only staff can send approved or for_main, even a false or empty
    # value, so an owner's edit can't undo staff's approval
    def approve(self):
        SubmittedQuest.objects.filter(pk=self.quest.pk).update(approved=True)

    def test_owner_can_edit_approved_quest_and_it_stays_approved(self):
        self.approve()
        # The fields the app's Edit Quest screen sends, as a multipart form
        response = client_for(self.user).patch(
            reverse("api-update-user-quest", args=[self.quest.id]),
            {"name": "Renamed", "instructions": "New steps", "explanation": "Why", "difficulty": 5,
             "access": AccessibleBy.EVERYONE},
            format="multipart")
        self.assertEqual(response.status_code, 202)
        self.quest.refresh_from_db()
        self.assertEqual((self.quest.name, self.quest.instructions, self.quest.difficulty),
                         ("Renamed", "New steps", 5))
        self.assertTrue(self.quest.approved)

    def test_owner_cannot_unapprove_own_quest(self):
        self.approve()
        for data in [{"approved": False}, {"approved": ""}, {"for_main": ""}, {"for_main": False}]:
            response = client_for(self.user).patch(reverse("api-update-user-quest", args=[self.quest.id]),
                                                   dict(data, name="Renamed"), format="json")
            self.assertEqual(response.status_code, 403, data)
        self.quest.refresh_from_db()
        self.assertTrue(self.quest.approved)
        self.assertEqual(self.quest.name, "My quest")


class UpdateUserJourneyTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.one = make_quest("One")
        self.two = make_quest("Two")
        self.journey = make_submitted_journey(self.user, quests=[self.one])
        make_submitted_quest(self.user, "Step", journey=self.journey, order=1, difficulty=4)

    def patch(self, data, user=None):
        return client_for(user or self.user).patch(reverse("api-update-user-journey", args=[self.journey.id]),
                                                   data, format="json")

    def test_partial_update(self):
        response = self.patch({"description": "New"})
        self.assertEqual(response.status_code, 202)
        self.journey.refresh_from_db()
        self.assertEqual(self.journey.description, "New")
        self.assertEqual(list(self.journey.quests.all()), [self.one])

    def test_replace_quests_from_string(self):
        self.patch({"submitted_quests": "Two, One"})
        order = SubmittedJourneyQuests.objects.filter(journey=self.journey).order_by("order")
        self.assertEqual([jq.quest for jq in order], [self.two, self.one])

    def test_replace_quests_from_list_skips_unknown_names(self):
        self.patch({"submitted_quests": ["Two", "Nope"]})
        self.assertEqual(list(self.journey.quests.all()), [self.two])

    def test_invalid_update(self):
        self.assertEqual(self.patch({"name": ""}).status_code, 400)

    def test_missing_journey(self):
        response = client_for(self.user).patch(reverse("api-update-user-journey", args=[999999]), {}, format="json")
        self.assertEqual(response.status_code, 404)

    def test_editing_approved_journey_does_not_publish_it(self):
        SubmittedJourney.objects.filter(pk=self.journey.pk).update(approved=True)
        response = self.patch({"name": "Unreviewed name"})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.data["name"], "Unreviewed name")
        self.assertFalse(Journey.objects.exists())

    def test_staff_approving_journey_does_not_publish_it(self):
        response = self.patch({"approved": True}, user=make_staff())
        self.assertEqual(response.status_code, 202)
        response = self.patch({"description": "Edit"}, user=make_staff("staff2"))
        self.assertEqual(response.status_code, 202)
        self.assertFalse(Journey.objects.exists())

    def test_other_users_cannot_approve_journey(self):
        client_for().patch(reverse("api-update-user-journey", args=[self.journey.id]), {"approved": True},
                           format="json")
        self.journey.refresh_from_db()
        self.assertFalse(self.journey.approved)

    def test_other_logged_in_user_cannot_edit_journey(self):
        response = self.patch({"description": "Hacked"}, user=make_user("bob"))
        self.assertEqual(response.status_code, 403)
        self.journey.refresh_from_db()
        self.assertNotEqual(self.journey.description, "Hacked")

    def test_owner_cannot_approve_own_journey(self):
        self.assertEqual(self.patch({"approved": True}).status_code, 403)
        self.journey.refresh_from_db()
        self.assertFalse(self.journey.approved)

    def test_owner_cannot_change_journey_owner_name(self):
        before = (self.journey.user_name, self.journey.email)
        self.patch({"user_name": "bob", "email": "bob@example.invalid"})
        self.journey.refresh_from_db()
        self.assertEqual((self.journey.user_name, self.journey.email), before)

    # Editing is strict: only staff can send approved or for_main, even a false or empty
    # value, so an owner's edit can't undo staff's approval
    def approve(self):
        SubmittedJourney.objects.filter(pk=self.journey.pk).update(approved=True)

    def test_owner_can_edit_approved_journey_and_it_stays_approved(self):
        self.approve()
        # The fields the app's Edit Journey screen sends, as a multipart form
        response = client_for(self.user).patch(
            reverse("api-update-user-journey", args=[self.journey.id]),
            {"name": "Renamed", "description": "New", "submitted_quests": "Two",
             "access": AccessibleBy.EVERYONE},
            format="multipart")
        self.assertEqual(response.status_code, 202)
        self.journey.refresh_from_db()
        self.assertEqual((self.journey.name, self.journey.description), ("Renamed", "New"))
        self.assertEqual(list(self.journey.quests.all()), [self.two])
        self.assertTrue(self.journey.approved)

    def test_owner_cannot_unapprove_own_journey(self):
        self.approve()
        for data in [{"approved": False}, {"approved": ""}, {"for_main": ""}, {"for_main": False}]:
            self.assertEqual(self.patch(dict(data, description="Changed")).status_code, 403, data)
        self.journey.refresh_from_db()
        self.assertTrue(self.journey.approved)
        self.assertNotEqual(self.journey.description, "Changed")

    def test_staff_can_unapprove_journey(self):
        self.approve()
        self.assertEqual(self.patch({"approved": False}, user=make_staff()).status_code, 202)
        self.journey.refresh_from_db()
        self.assertFalse(self.journey.approved)


class AIQuestTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()

    def ai_output(self, count):
        return AIOutputList(results=[
            SingularAIOutput(name=f"AI quest {i}", description="Desc", estimated_time=10, instructions="Do it",
                             explanation="Because", difficulty=3)
            for i in range(count)
        ])

    def patch_openai(self, count):
        responses = mock.Mock()
        responses.parse.return_value = SimpleNamespace(output_parsed=self.ai_output(count))
        return mock.patch.object(openai_client, "responses", responses)

    def test_returns_todays_quests_without_calling_openai(self):
        AIGeneratedUserQuest.objects.create(user_name=self.user.username, name="Existing", description="Desc")
        response = client_for(self.user).get(reverse("api-get-ai-generated-quests"))
        self.assertEqual([q["name"] for q in response.data], ["Existing"])
        self.assertTrue(response.data[0]["is_ai_generated"])

    def test_generates_quests_when_none_exist(self):
        with self.patch_openai(2) as responses:
            response = client_for(self.user).get(reverse("api-get-ai-generated-quests"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 2)
        self.assertEqual(AIGeneratedUserQuest.objects.filter(user_name=self.user.username).count(), 2)
        responses.parse.assert_called_once()

    def test_extra_results_are_ignored(self):
        with self.patch_openai(5):
            response = client_for(self.user).get(reverse("api-get-ai-generated-quests"))
        self.assertEqual(len(response.data), views.AI_QUEST_GENERATION_COUNT)

    def test_fewer_results_than_requested(self):
        with self.patch_openai(1):
            self.assertEqual(len(client_for(self.user).get(reverse("api-get-ai-generated-quests")).data), 1)

    def test_inactive_quests_are_replaced(self):
        AIGeneratedUserQuest.objects.create(user_name=self.user.username, name="Old", description="D", active=False)
        with self.patch_openai(2):
            names = [q["name"] for q in client_for(self.user).get(reverse("api-get-ai-generated-quests")).data]
        self.assertNotIn("Old", names)

    def test_generate_new_deactivates_todays_quests(self):
        old = AIGeneratedUserQuest.objects.create(user_name=self.user.username, name="Old", description="D")
        with self.patch_openai(2):
            response = client_for(self.user).post(reverse("api-generate-new-ai-quests"))
        self.assertEqual(response.status_code, 201)
        self.assertEqual(len(response.data), 2)
        old.refresh_from_db()
        self.assertFalse(old.active)

    def test_requires_login(self):
        self.assertEqual(client_for().get(reverse("api-get-ai-generated-quests")).status_code, 401)
        self.assertEqual(client_for().post(reverse("api-generate-new-ai-quests")).status_code, 401)

    def test_model_input_includes_history_and_level(self):
        AIGeneratedUserQuest.objects.create(user_name=self.user.username, name="Past AI quest", description="D")
        quest = make_quest("Liked", instructions="Breathe slowly")
        QuestCompletion.objects.create(user=self.user, quest=quest, completed_count=3)
        mine = make_submitted_quest(self.user, instructions="Write a note")
        SubmittedQuestCompletion.objects.create(user=self.user, quest=mine)

        system, user_message = views.create_model_input(self.user)
        self.assertIn("Past AI quest", system["content"])
        self.assertIn("Breathe slowly", system["content"])
        self.assertIn("Write a note", system["content"])
        self.assertIn("'beginner'", system["content"])
        self.assertIn(f"generate {views.AI_QUEST_GENERATION_COUNT} quest(s)", user_message["content"])

    def test_progress_level_thresholds(self):
        quests = [make_quest(f"Q{i}") for i in range(20)]
        for count, level in [(0, "beginner"), (4, "beginner"), (5, "intermediate"), (19, "intermediate"),
                             (20, "advanced")]:
            QuestCompletion.objects.filter(user=self.user).delete()
            for quest in quests[:count]:
                QuestCompletion.objects.create(user=self.user, quest=quest)
            self.assertEqual(views.get_user_progress_level(self.user), level, count)

    def test_generate_quest_image(self):
        images = mock.Mock()
        images.generate.return_value = SimpleNamespace(
            created=123, data=[SimpleNamespace(b64_json=base64.b64encode(b"png bytes").decode())])
        with mock.patch.object(openai_client, "images", images):
            image = views.generate_and_return_quest_image(SimpleNamespace(name="Quest", description="Desc"))
        self.assertEqual(image.name, "123.png")
        self.assertEqual(image.read(), b"png bytes")


class JourneyAdminTests(ApiTestCase):

    def test_journey_admin_list_shows_tags(self):
        journey = make_journey("Tagged")
        journey.tags.add("calm", "focus")
        superuser = make_user("root")
        superuser.is_staff = superuser.is_superuser = True
        superuser.save()
        self.client.force_login(superuser)
        response = self.client.get(reverse("admin:journeys_journey_changelist"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "calm")
        self.assertContains(response, "focus")


class PublishSubmittedQuestsTests(ApiTestCase):
    """#203: the admin action "Publish selected submitted quests if approved" never published
    anything. It also required for_main, which is always False for new quests and read-only
    in the admin page, so approved quests were silently skipped."""

    def setUp(self):
        super().setUp()
        self.user = make_user()
        staff = make_user("root")
        staff.is_staff = staff.is_superuser = True
        staff.save()
        self.client.force_login(staff)

    def publish(self, *quests):
        response = self.client.post(reverse("admin:journeys_submittedquest_changelist"), {
            "action": "publish_submitted_quests",
            "_selected_action": [quest.id for quest in quests],
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        return [str(message) for message in response.context["messages"]]

    def published_names(self):
        return sorted(Quest.objects.values_list("name", flat=True))

    def test_publishes_an_approved_quest(self):
        quest = make_submitted_quest(self.user, "A Momentary Silence", approved=True)
        self.assertFalse(quest.for_main)
        self.publish(quest)
        self.assertEqual(self.published_names(), ["A Momentary Silence"])

    def test_skips_a_quest_that_is_not_approved(self):
        self.publish(make_submitted_quest(self.user, "Draft"))
        self.assertEqual(self.published_names(), [])

    def test_published_quest_keeps_its_details(self):
        quest = make_submitted_quest(self.user, "Breathe", approved=True, difficulty=4, estimated_time=15,
                                     instructions="Sit still", explanation="It helps", survey_question="How?",
                                     numeric_description="Minutes", numeric_unit="min")
        self.publish(quest)
        published = Quest.objects.get(name="Breathe")
        self.assertEqual(
            (published.description, published.difficulty, published.estimated_time, published.instructions,
             published.explanation, published.survey_question, published.numeric_description,
             published.numeric_unit),
            (quest.description, 4, 15, "Sit still", "It helps", "How?", "Minutes", "min"))

    def test_publishing_twice_does_not_make_a_duplicate(self):
        quest = make_submitted_quest(self.user, "Breathe", approved=True)
        self.publish(quest)
        self.publish(quest)
        self.assertEqual(self.published_names(), ["Breathe"])

    def test_quest_with_missing_details_is_reported_not_published(self):
        quest = make_submitted_quest(self.user, "", approved=True)
        messages = self.publish(quest)
        self.assertEqual(self.published_names(), [])
        self.assertIn(f"Couldn't publish 1 quest with missing details: #{quest.id}.", messages)

    def test_says_what_was_published_and_what_was_skipped(self):
        make_quest("Already there")
        messages = self.publish(make_submitted_quest(self.user, "Breathe", approved=True),
                                make_submitted_quest(self.user, "Draft"),
                                make_submitted_quest(self.user, "Already there", approved=True))
        self.assertIn("Published 1 quest: Breathe.", messages)
        self.assertIn("Skipped 1 quest that isn't approved: Draft.", messages)
        self.assertIn("Skipped 1 quest already in the main list: Already there.", messages)


class SlowAdminEmailTests(APITransactionTestCase):
    """#202: sharing a quest or journey with Everyone emails the team. The email used to be
    sent before the response, with no timeout, so a slow mail server kept the user waiting
    past Heroku's 30-second limit: they saw "service temporarily unavailable" even though
    their quest or journey was already saved.

    Uses real commits (APITransactionTestCase) so these tests don't depend on how the fix
    schedules the email, e.g. after the transaction commits or in a background thread.
    """

    SLOW_EMAIL_SECONDS = 3

    def setUp(self):
        cache.clear()
        self.user = make_user()
        make_quest("One")
        self.subjects = []
        self.attempted = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()

        def slow_send_messages(messages):
            # Like an SMTP server that takes a while to answer
            self.subjects.extend(message.subject for message in messages)
            self.attempted.set()
            self.release.wait(timeout=self.SLOW_EMAIL_SECONDS)
            self.finished.set()
            return len(messages)

        patcher = mock.patch("django.core.mail.backends.locmem.EmailBackend.send_messages",
                             side_effect=slow_send_messages)
        patcher.start()
        self.addCleanup(patcher.stop)
        # Let a background send finish before the test database is flushed
        self.addCleanup(lambda: self.finished.wait(timeout=self.SLOW_EMAIL_SECONDS))
        self.addCleanup(self.release.set)

    def assert_responds_before_the_email_is_sent(self, post, subject):
        started = time.monotonic()
        response = post()
        elapsed = time.monotonic() - started
        self.release.set()

        self.assertEqual(response.status_code, 201)
        self.assertLess(elapsed, 1, "the response waited for the admin email")
        self.assertTrue(self.attempted.wait(timeout=2), "the admin email was never sent")
        self.assertEqual(self.subjects, [subject])

    def test_public_quest_responds_without_waiting_for_the_email(self):
        data = {"name": "Mine", "description": "Desc", "accessibleBy": AccessibleBy.EVERYONE, "difficulty": 3}
        self.assert_responds_before_the_email_is_sent(
            lambda: client_for(self.user).post(reverse("api-new-quest"), data, format="json"),
            "New User Submitted Quest!")
        self.assertTrue(SubmittedQuest.objects.filter(name="Mine").exists())

    def test_public_journey_responds_without_waiting_for_the_email(self):
        data = {"name": "Mine", "description": "Desc", "accessibleBy": AccessibleBy.EVERYONE,
                "submitted_quests": "One"}
        self.assert_responds_before_the_email_is_sent(
            lambda: client_for(self.user).post(reverse("api-submit-journeys"), data, format="json"),
            "New user submitted journey!")
        self.assertTrue(SubmittedJourney.objects.filter(name="Mine").exists())


class EmailTimeoutTests(SimpleTestCase):
    """#202: without EMAIL_TIMEOUT, a mail server that never answers can hold any request that
    sends email (signup, password reset, admin notices) until Heroku gives up at 30 seconds."""

    def test_email_timeout_is_set_below_herokus_limit(self):
        self.assertIsNotNone(settings.EMAIL_TIMEOUT)
        self.assertLessEqual(settings.EMAIL_TIMEOUT, 20)
