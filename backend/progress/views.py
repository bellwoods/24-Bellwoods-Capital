from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import F, Q
from django.urls import reverse
from django.shortcuts import redirect
import math
from rest_framework.fields import empty  # is this import being used?
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from rest_framework.generics import get_object_or_404

from questdata.models import *
from .models import *
from journeys.models import *
from journeys.serializers import JourneySerializer, QuestSerializer, SubmittedJourneySerializer
from .serializers import CompletedProgressSerializer
from users.urls import *

from datetime import date

import datetime
from datetime import date, timedelta
from django.test import RequestFactory
from django.http import JsonResponse
from django.utils import timezone as dj_timezone

from pytz import timezone as pytz_timezone, UnknownTimeZoneError

from journeys.views import *

factory = RequestFactory()


def record_completion_log(log_model, **lookup):
    """ Mark today as the last time the user completed this quest or journey, creating the
    log row the first time. last_log is auto_now, so saving the row sets it to today.
    filter().first() rather than get(): users who already have duplicate rows (#124)
    shouldn't get an error, and nothing new is added for them.
    """
    log = log_model.objects.filter(**lookup).first()
    if log is None:
        log_model.objects.create(**lookup)
    else:
        log.save(update_fields=["last_log"])

# Create your views here.

"""
@api_view(['POST'])
def favourite_quest(request, qid):
    user = request.user
    quest = Quest.objects.get(id=qid)
    qprog = Progress.objects.get(user=user, quest=quest)
    qprog.favourite = True
    qprog.save()
    return Response({"Success": "success"})
"""

#Controls how many times you can do the same quest before the returns stop diminishing. See the
# update_relevancy_score function for details.
RECOMMENDATION_ALGORITHM_SATURATION_COUNT = 5

#Controls how much the gains are multiplied by when doing a builtin quest.
RECOMMENDATION_ALGORITHM_BUILTIN_MULTIPLIER = 2

# Controls the rate of exponential decay for the recommendation algorithm
RECOMMENDATION_ALGORITHM_DECAY_RATE = 0.6

STREAK_MILESTONE_DAYS = 7
STREAK_MILESTONE_XP_REWARD = 5
STREAK_MILESTONE_COIN_REWARD = 250

@api_view(['GET'])
def progress(request, jid):
    user = request.user
    journey = Journey.objects.get(id=jid)
    q = journey.quests.all()
    quests = QuestSerializer(q, many=True, context={'request': request}).data
    completed_quests = []
    skipped_quests = []

    # If you are looking at this with the intention of figuring out how to make Quests repeat,
    # There is a functional version in the Repeating-Quests GitHUb branch.
    for quest in q:
        qset = Progress.objects.filter(user=user, quest=quest, journey=journey)
        if qset:
            for cquest in qset:
                if cquest.progress == QUEST_COMPLETE:
                    completed_quests.append(
                        QuestSerializer(instance=cquest.quest, context={'request': request}).data)
                elif cquest.progress == QUEST_SKIPPED:
                    skipped_quests.append(
                        QuestSerializer(instance=cquest.quest, context={'request': request}).data)

    return Response({"completed": completed_quests, "skipped": skipped_quests})


'''
Helper function to update streaks for a user
Used for both submitted and non-submitted quests
'''
def get_streak_timezone(request):
    """Use the device's IANA timezone. Apps that don't send X-Timezone (such as the App Store
    build) get the timezone saved on the user's profile, and otherwise the server default."""
    def saved_timezone():
        user = getattr(request, 'user', None)
        if user is None or not user.is_authenticated:
            return None
        return UserMeta.objects.filter(user=user).values_list('streak_timezone', flat=True).first()

    # The saved timezone is only looked up when the header is missing or invalid
    for name in (lambda: request.headers.get('X-Timezone'), saved_timezone):
        name = name()
        if name:
            try:
                return pytz_timezone(name)
            except UnknownTimeZoneError:
                pass
    return dj_timezone.get_default_timezone()


def update_streaks(user, user_timezone=None):
    """Update a user's streak and return a newly reached weekly milestone.

    Returning ``None`` when the streak does not advance keeps same-day quest
    completions from granting a milestone reward more than once.
    """
    try:
        # Update this user's streak entry
        streak_res = Streaks.objects.filter(user=user).select_for_update()

        # Get the user's timezone
        user_timezone = user_timezone or dj_timezone.get_default_timezone()

        # Get the current date in the user's timezone
        now = dj_timezone.now()
        today = now.astimezone(user_timezone).date()

        if streak_res.exists():
            streak_res = streak_res[0]
            last_logged = streak_res.last_logged
            current_streak = streak_res.streak
            current_longest_streak = streak_res.longest_streak

            if last_logged.astimezone(user_timezone).date() != today and last_logged.astimezone(user_timezone).date() == (today - timedelta(days=1)):
                streak_res.streak = current_streak + 1
                streak_res.last_logged = now # Continue saving the date in the default (UTC) timezone by convention
                # Streaks(user=user, streak=(current_streak + 1), last_logged=date.today).save()

                # Update the longest streak if the current streak is longer
                if (current_streak + 1) > current_longest_streak:
                    streak_res.longest_streak = current_streak + 1

                streak_res.save()

                if streak_res.streak % STREAK_MILESTONE_DAYS == 0:
                    return streak_res.streak

            elif last_logged.astimezone(user_timezone).date() != today:

                streak_res.streak = 1
                streak_res.last_logged = now # Continue saving the date in the default (UTC) timezone by convention

                streak_res.save()

        else:
            print("No streaks found")
            Streaks(user=user, streak=1, last_logged=now, longest_streak=1).save()

        return None

    except Exception as e:
        print("Updating Streak Failed.")
        raise e


def add_xp(user, xp_gain):
    """Add an XP amount, applying level-ups and monthly XP tracking."""
    try:
        user_metadata = UserMeta.objects.get(user=user)
    except UserMeta.DoesNotExist:
        return

    accumulated_xp = user_metadata.xp_carryover + xp_gain
    user_metadata.monthly_xp += xp_gain
    levels_gained = 0
    while True:
        xp_for_level_up = user_metadata.get_level_xp_requirement()
        if accumulated_xp < xp_for_level_up:
            break
        accumulated_xp -= xp_for_level_up
        levels_gained += 1

    user_metadata.level += levels_gained
    user_metadata.xp_carryover = accumulated_xp

    user_metadata.save()


def update_xp(user, quest):
    xp_gain = max(1, quest.difficulty) if quest.difficulty is not None else 1
    add_xp(user, xp_gain)


def update_streak_and_reward(user, user_timezone=None):
    """Advance the streak and grant a reward for a newly reached milestone."""
    milestone = update_streaks(user, user_timezone)
    if milestone is None:
        return None

    add_xp(user, STREAK_MILESTONE_XP_REWARD)
    UserMeta.objects.filter(user=user).update(
        coins=F("coins") + STREAK_MILESTONE_COIN_REWARD
    )
    return milestone


def update_relevancy_score(user, type, builtin, type_completion_count, quest_completion_count):
    score_record, _  = UserQuestTypesRelevancyScore.objects.get_or_create(user=user, type=type)

    # Exponential decay, with the base value of 1
    value_to_increase = (1 - RECOMMENDATION_ALGORITHM_DECAY_RATE) ** type_completion_count

    # If the user has completed a builtin quest, the gains are multiplied by the relevant multiplier
    if builtin:
        value_to_increase = value_to_increase * RECOMMENDATION_ALGORITHM_BUILTIN_MULTIPLIER

    # If the user has completed this specific quest before, the gains are further reduced
    # by a factor of how many times they have completed it.
    value_to_increase = max(value_to_increase / quest_completion_count,
                            value_to_increase / RECOMMENDATION_ALGORITHM_SATURATION_COUNT)

    score_record.relevancy_score = score_record.relevancy_score + value_to_increase
    score_record.save()


def create_or_update_type_completion_record(user, type):
    """
    Creates or updates a record of the user completing a specific type of quest.
    Returns how many times, including this completion, the user has completed this type
    of quest. The return value of this function is used in deciding how much to increase
    the relevancy score of this type.

    """
    result = 1
    completion, created = QuestTypeCompletion.objects.get_or_create(user=user, type=type)

    if not created:
        result = completion.completed_count + 1
        completion.completed_count = completion.completed_count + 1
        completion.save()

    return result


def create_or_update_quest_completion_record(user, quest, builtin):
    """
    Creates or updates a record of the user completing a quest. Returns how many times,
    including this completion, the user has completed that quest.

    """
    result = 1
    if builtin:
        completion, created = QuestCompletion.objects.get_or_create(user=user, quest=quest)
        # If the record isn't a new record, update and store its completion count
        if not created:
            result = completion.completed_count + 1
            completion.completed_count = completion.completed_count + 1
            completion.save()


    else:
        completion, created = SubmittedQuestCompletion.objects.get_or_create(user=user, quest=quest)
        if not created:
            result = completion.completed_count + 1
            completion.completed_count = completion.completed_count + 1
            completion.save()

    return result


def trigger_quest_completion_action(user, quest, type, builtin):
    """
    Function that is called in the complete_quest functions to trigger updates to the
    recommendation system.

    """
    type_completion_count = create_or_update_type_completion_record(user, type)

    quest_completion_count = create_or_update_quest_completion_record(user, quest, builtin)

    update_relevancy_score(user, type, builtin, type_completion_count, quest_completion_count)


# The completion endpoints make several related writes (feedback, streak, XP, logs, history),
# so each runs in one transaction: if any write fails, they are all rolled back.
@api_view(['POST'])
@transaction.atomic
def complete_quest(request, qid):
    user = request.user
    quest = Quest.objects.get(id=qid)

    # Calculate the quest score for the algorithm. The weights can be adjusted.
    feeling_weight = 0.325
    quest_rating_weight = 0.425
    survey_answer_weight = 0.05
    avg_score_weight = 0.20

    # Case when complete quest from the playground
    try:
        jid = int(request.data['jid'])
    except:
        jid = 0
    if (jid == 0):

        user = request.user
        answer = request.data["answer"]
        feeling_rating = request.data["feeling_rating"]
        quest_rating = request.data["quest_rating"]
        survey_answer = request.data["survey_answer"]
        numeric_field = request.data.get("numeric_field", None)

        QuestFeedback(user=user, quest=quest, answer=answer,
                      feeling_rating=feeling_rating,
                      quest_rating=quest_rating,
                      survey_answer=survey_answer,
                      numeric_field=numeric_field).save()
        # update average quest score
        quest_score = quest_rating_weight * quest_rating + feeling_weight * feeling_rating + \
            survey_answer_weight * 10 * \
            (1 / (1 + math.exp(-len(survey_answer))))

        try:
            qscore_to_update = Quest_Score.objects.get(quest=quest)
            qscore_to_update.score += quest_score
            qscore_to_update.num_times += 1
            qscore_to_update.save()
        except:
            qscore_to_update = Quest_Score(
                quest=quest, score=quest_score, num_times=1)
            qscore_to_update.save()

        for tag in quest.tags.all():

            try:
                user_tag_score = user.tag_scores.get(
                    tag=Tag.objects.get(name=tag))

                user_tag_score.score += quest_score
                user_tag_score.count += 1
                user_tag_score.save()

            except Exception as e:
                new_tag = Tag.objects.get(name=tag)

                usertagscore = UserTagScore(
                    tag=new_tag, score=quest_score, count=1)
                usertagscore.save()
                user.tag_scores.add(usertagscore)

    # Case when complete quest from a journey
    else:
        try:
            journey = Journey.objects.get(id=int(request.data['jid']))
            qset = Progress.objects.filter(
                quest=quest, user=user, journey=journey)
            if qset:
                for q in qset:

                    # Skipped quests can still be completed later
                    if q.progress != QUEST_COMPLETE:
                        q.progress = QUEST_COMPLETE
                        q.save()
                        break

            else:
                Progress(quest=quest, journey=journey,
                         user=user, progress=1).save()
        except:
            pass

        try:
            journey = SubmittedJourney.objects.get(id=int(request.data['jid']))
            qset = SubmittedProgress.objects.filter(
                quest=quest, user=user, journey=journey)
            if qset:
                for q in qset:

                    # Skipped quests can still be completed later
                    if q.progress != QUEST_COMPLETE:
                        q.progress = QUEST_COMPLETE
                        q.save()
                        break

            else:
                SubmittedProgress(quest=quest, journey=journey,
                         user=user, progress=1).save()
        except:
            pass

        user = request.user
        answer = request.data["answer"]
        feeling_rating = request.data["feeling_rating"]
        quest_rating = request.data["quest_rating"]
        survey_answer = request.data["survey_answer"]
        numeric_field = request.data.get("numeric_field", None)

        # Calculate the quest score for the algorithm. The weights can be adjusted.

        try:
            qscore = Quest_Score.objects.get(quest=quest, num_times__gt=0)
            if qscore:
                avg_quest_score = qscore.score / qscore.num_times
            else:
                avg_quest_score = 0
        except:
            avg_quest_score = 0
        quest_score = quest_rating_weight * quest_rating + feeling_weight * feeling_rating + \
            survey_answer_weight * 10 * \
            (1 / (1 + math.exp(-len(survey_answer))))

        try:
            qscore_to_update = Quest_Score.objects.get(quest=quest)
            qscore_to_update.score += quest_score
            qscore_to_update.num_times += 1
            qscore_to_update.save()
        except:
            qscore_to_update = Quest_Score(
                quest=quest, score=quest_score, num_times=1)
            qscore_to_update.save()

        quest_score += avg_score_weight * avg_quest_score

        # Now find the tags associated with the journey and update it in the tag score model

        print("ASJDKALJDLAKSJDLKJLAJDLKASJDLAJDLJALDJSLJDALSDLJAK")

        for tag in quest.tags.all():

            try:
                user_tag_score = user.tag_scores.get(
                    tag=Tag.objects.get(name=tag))

                user_tag_score.score += quest_score
                user_tag_score.count += 1
                user_tag_score.save()

            except Exception as e:
                new_tag = Tag.objects.get(name=tag)

                usertagscore = UserTagScore(
                    tag=new_tag, score=quest_score, count=1)
                usertagscore.save()
                user.tag_scores.add(usertagscore)
        if isinstance(journey, Journey): # Only provide feedback if this was a builtin journey
            QuestFeedback(user=user, quest=quest, answer=answer,
                          feeling_rating=feeling_rating,
                          quest_rating=quest_rating,
                          survey_answer=survey_answer, journey=journey, numeric_field=numeric_field).save()

    update_streak_and_reward(user, get_streak_timezone(request))
    update_xp(user, quest)

    record_completion_log(QuestLog, user=user, quest=quest)

    user_meta = get_object_or_404(UserMeta, user=request.user)
    user_meta.num_quests_completed += 1
    user_meta.coins += quest.difficulty * 100
    user_meta.save()

    complete_history(quest, user)
    trigger_quest_completion_action(user, quest, quest.type, True)


    return Response({"Success": "Success"})

def is_journey_complete(journey, user):
    """ Helper function that determines if a given journey is complete."""
    # Check if all historicalquests tied to this journey that are completed is
    # equal to the number of quests.
    quests = journey.quests.all()
    for quest in quests:
        typ = ContentType.objects.get_for_model(Quest)
        hquest = HistoricalQuest.objects.filter(quest_id=quest.id,content_type=typ).first()
        if hquest is not None:
            if not hquest.completed:
                return False
        else:
            return False
    print("JOURNEY IS COMPLETE")
    return True

@api_view(['POST'])
@transaction.atomic
def complete_submitted_quest(request, qid):
    user = request.user
    quest = SubmittedQuest.objects.get(id=qid)

    answer = request.data["answer"]
    feeling_rating = request.data["feeling_rating"]
    quest_rating = request.data["quest_rating"]
    survey_answer = request.data["survey_answer"]
    numeric_field = request.data.get("numeric_field", None)

    SubmittedQuestFeedback(user=user, quest=quest, answer=answer,
                           feeling_rating=feeling_rating,
                           quest_rating=quest_rating,
                           survey_answer=survey_answer,
                           numeric_field=numeric_field).save()

    update_streak_and_reward(user, get_streak_timezone(request))
    update_xp(user, quest)

    record_completion_log(SubmittedQuestLog, user=user, quest=quest)

    user_meta = get_object_or_404(UserMeta, user=request.user)
    user_meta.num_quests_completed += 1
    user_meta.save()

    complete_history(quest, user)
    trigger_quest_completion_action(user, quest, quest.type, False)

    return Response({"Success": "Success"})

@api_view(['POST'])
@transaction.atomic
def complete_ai_generated_user_quest(request, qid):
    user = request.user
    quest = AIGeneratedUserQuest.objects.get(id=qid)

    answer = request.data["answer"]
    feeling_rating = request.data["feeling_rating"]
    quest_rating = request.data["quest_rating"]
    survey_answer = request.data["survey_answer"]
    numeric_field = request.data.get("numeric_field", None)

    AIGeneratedUserQuestFeedback(user=user, quest=quest, answer=answer,
                                 feeling_rating=feeling_rating,
                                 quest_rating=quest_rating,
                                 survey_answer=survey_answer,
                                 numeric_field=numeric_field).save()

    update_streak_and_reward(user, get_streak_timezone(request))
    update_xp(user, quest)

    record_completion_log(AIGeneratedUserQuestLog, user=user, quest=quest)

    user_meta = get_object_or_404(UserMeta, user=request.user)
    user_meta.num_quests_completed += 1
    user_meta.save()

    # No complete_history here: HistoricalQuest only accepts Quests and SubmittedQuests, so saving
    # one for an AI-generated quest raises and would roll back the whole completion.

    return Response({"Success": "Success"})

@api_view(['POST'])
@transaction.atomic
def complete_locked_quest(request, qid):
    """Completes a quest bought from the shop (a LockedQuest).

    Shop quests are their own model, so their ids don't match Quest ids and they
    can't go through complete_quest. Only a user who has bought the quest can
    complete it. Completing it updates the streak, XP and number of quests
    completed. Shop quests have no feedback, log or history tables, so the
    feedback fields in the request aren't stored.
    """
    user = request.user
    quest = get_object_or_404(LockedQuest, id=qid)

    if not user.unlocked_quests.filter(pk=quest.pk).exists():
        return Response({"details": "Buy this quest in the shop before completing it."}, status=403)

    update_streak_and_reward(user, get_streak_timezone(request))
    update_xp(user, quest)

    user_meta = get_object_or_404(UserMeta, user=user)
    user_meta.num_quests_completed += 1
    user_meta.save()

    return Response({"Success": "Success"})

def complete_history(quest, user):
    """ Helper function for when a quest is completed. It
    updates the appropriate HistoricalQuest and HistoricalJourney instances."""

    # Update existing HistoricalQuest or create a new one.
    # create_def = {'user': user, 'content_type': ContentType.objects.get_for_model(quest)
    #     ,'quest_id': quest.id,'favourite': False, 'unlocked': True,
    #               'completed': True}
    # HistoricalQuest.objects.update_or_create(content_type_id=quest.id,defaults={'completed': True})
    typ = ContentType.objects.get_for_model(quest)
    create_def = {"completed": True}
    obj, created = HistoricalQuest.objects.update_or_create(
        quest_id=quest.id, content_type=typ,user=user, defaults=create_def)
    # If a history for this quest was created then update the other fields
    if created:
        obj.user = user
        obj.content_type = typ
        obj.quest_id = quest.id
        obj.favourite = False
        obj.unlocked = True
        obj.save()

    if typ == ContentType.objects.get_for_model(Quest):
        # Update related journeys
        jtype = ContentType.objects.get_for_model(Journey)
        complete_update_hist_j(quest.journey_quests.all(),jtype, user)
        jtype = ContentType.objects.get_for_model(SubmittedJourney)
        complete_update_hist_j(quest.submittedjourney_quests.all(), jtype, user)

def complete_update_hist_j(journeys, jtype, user):
    """Helper function that updates the history of the given journeys if one if
    its quests have been completed."""
    for journey in journeys:
        # Skip on creating a history if there is an incomplete quest
        if is_journey_complete(journey,user):
            create_def={"completed": True}
            obj, created = HistoricalJourney.objects.update_or_create(
                journey_id=journey.id,content_type=jtype,user=user,defaults=create_def)
            if created:
                obj.user = user
                obj.content_type = jtype
                obj.journey_id=journey.id
                obj.favourite=False
                obj.unlocked=True
                obj.save()

@api_view(['POST'])
@transaction.atomic
def skip_quest(request, qid):
    """Passes on a quest in one of the user's active journeys.

    The body must have the jid of the journey the quest is in. A skipped quest
    counts as done when checking whether the journey is finished, but the user
    earns nothing for it: no XP, coins, streak, feedback, logs or history.
    The user can still complete a skipped quest later.

    Built-in and user-made journeys can share an id, so the quest's progress
    row in a built-in journey is used first, then one in a user-made journey,
    the same order as check_complete_journey.
    """
    user = request.user
    quest = get_object_or_404(Quest, id=qid)
    try:
        jid = int(request.data["jid"])
    except (KeyError, TypeError, ValueError):
        return Response({"details": "Give the jid of the journey this quest is in."}, status=400)

    rows = Progress.objects.filter(user=user, quest=quest, journey_id=jid)
    if not rows.exists():
        rows = SubmittedProgress.objects.filter(user=user, quest=quest, journey_id=jid)
    if not rows.exists():
        return Response({"details": "This quest isn't in one of your journeys."}, status=404)
    if rows.filter(progress=QUEST_COMPLETE).exists():
        return Response({"details": "This quest is already completed."}, status=400)

    rows.update(progress=QUEST_SKIPPED)
    return Response({"Success": "Success"})

@api_view(['GET'])
def check_complete_journey(request, jid):
    user = request.user
    journey = Journey.objects.filter(id=jid).first()
    if journey is not None:
        return check_complete_builtinjourney(request, user, journey)
    journey = SubmittedJourney.objects.filter(id=jid).first()
    if journey is not None:
        return check_complete_submitted_journey(request, user, journey)
    return Response({"response": "Failure"})

def check_complete_submitted_journey(request, user, journey):
    q = journey.quests.all()
    if not q.exists() or not user.active_subjourneys.filter(pk=journey.pk).exists():
        return JsonResponse({"response": "false"})
    complete = True
    try:
        journey_quests = SubmittedProgress.objects.filter(user=user, journey=journey)

        # Missing progress is incomplete too; checking only existing rows can
        # finish a journey whose remaining quests have never been attempted.
        for quest in q:
            progress = journey_quests.filter(quest=quest).first()
            if progress is None or progress.progress not in QUEST_DONE:
                complete = False
                break

    except SubmittedProgress.DoesNotExist as e:
        complete = False
    except Exception as e:
        complete = False
        print("Check submitted journey progress failed")
        print(e)

    if complete:
        for quest in q:
            qset = SubmittedProgress.objects.filter(
                user=user, quest=quest, journey=journey)
            prog = qset.first()
            if prog is not None:
                prog.delete()

        # Construct a request to send to active journeys in users/views.py
        # We want to tell the program to drop the journey for the user.
        # We are also using RequestFactory to create the request.
        url = reverse(viewname="api-active-journeys",
                      kwargs={'jid': journey.pk})
        auth_header = {"HTTP_AUTHORIZATION": request.headers["Authorization"]}
        new_request = factory.delete(path=url, **auth_header)
        new_request.user = user

        # User journeys will need to have logs created in the future.

        # Call the active journeys function to drop the journey
        print("USER JOURNEY IS COMPLETE - DELETING")
        user.active_subjourneys.remove(SubmittedJourney.objects.get(id=journey.pk))

        return JsonResponse({"response":
                                 "true"})
    else:
        return JsonResponse({"response": "false"})

def check_complete_builtinjourney(request, user, journey):
    q = journey.quests.all()
    # The success response is a completion event, not a reusable progress flag.
    if not q.exists() or not user.active_journeys.filter(pk=journey.pk).exists():
        return JsonResponse({"response": "false"})
    complete = True
    try:
        journey_quests = Progress.objects.filter(user=user, journey=journey)

        for quest in q:
            print("Going through quests, curr one is " + str(quest.name))
            qset = journey_quests.filter(quest=quest)
            if not qset.exists() or qset.first().progress not in QUEST_DONE:
                complete = False
                break
            else:
                print("Quest progress is " + str(qset.first().progress))

    except Exception as e:
        complete = False
        print("Check journey progress failed | " + str(e))
        raise Exception()

    if complete:
        for quest in q:
            qset = Progress.objects.filter(
                user=user, quest=quest, journey=journey)
            prog = qset.first()
            if prog is not None:
                prog.delete()

        # Construct a request to send to active journeys in users/views.py
        # We want to tell the program to drop the journey for the user.
        # We are also using RequestFactory to create the request.
        url = reverse(viewname="api-active-journeys",
                      kwargs={'jid': journey.pk})
        auth_header = {"HTTP_AUTHORIZATION": request.headers["Authorization"]}
        new_request = factory.delete(path=url, **auth_header)
        new_request.user = user

        journey = Journey.objects.get(id=journey.pk)
        record_completion_log(JourneyLog, journey=journey, user=user)

        # Call the active journeys function to drop the journey
        user.active_journeys.remove(Journey.objects.get(id=journey.pk))
        print("DROPPING JOURNEY - THROUGH CHECK")

        return JsonResponse({"response":
                             "true"})
    else:
        return JsonResponse({"response": "false"})


@api_view(['GET'])
def incomplete_journey(request):
    user = request.user
    journeys = Journey.objects.all()
    incomplete_journey = []
    # complete_journey = []

    # completed journeys
    completed = []
    for journey in journeys:
        q = journey.quests.all()
        # quests = []
        # for qid in q:
        #     quests.append(Quest.objects.get(id = qid))

        quests = QuestSerializer(q, many=True, context={
                                 'request': request}).data
        data = JourneySerializer(instance=journey, context={
                                 'request': request}).data
        data['quests'] = quests
        incomplete = False
        for quest in q:
            qset = Progress.objects.filter(
                user=user, quest=quest, journey=journey)
            if not qset.exists():
                incomplete = True
                break
            progress_obj = qset.first()
            if progress_obj.progress not in QUEST_DONE:
                incomplete = True
                break
        if incomplete:
            continue
        completed.append(journey)
        # complete_journey.append(data)

    # incompleted journeys
    incompleted = []
    for j in journeys:
        if (j not in completed):
            incompleted.append(j)

    for j in incompleted:
        progress = False
        q = j.quests.all()
        quests = QuestSerializer(q, many=True, context={
                                 'request': request}).data
        data = JourneySerializer(instance=j, context={'request': request}).data
        data['quests'] = quests
        # quests = []
        # for qid in q:
        #     quests.append(Quest.objects.get(id = qid))

        for quest in q:
            qset = Progress.objects.filter(user=user, quest=quest, journey=j)
            if qset:
                progress = True
                break
        if progress:
            incomplete_journey.append(data)

    # User-made journeys keep their progress in SubmittedProgress, so the loop above never finds them.
    for j in user.active_subjourneys.all():
        progress = SubmittedProgress.objects.filter(user=user, journey=j)
        if progress.exists() and all(p.progress in QUEST_DONE for p in progress):
            continue
        quests = [jq.quest for jq in SubmittedJourneyQuests.objects.filter(journey=j).order_by("order")]
        data = SubmittedJourneySerializer(instance=j, context={'request': request}).data
        data['quests'] = QuestSerializer(quests, many=True, context={'request': request}).data
        data['is_user_journey'] = True
        incomplete_journey.append(data)

    return Response(incomplete_journey)


@api_view(['DELETE'])
def drop_journey(request, jid):
    user = request.user
    pset = Progress.objects.filter(user=user)
    if pset:
        for progress in pset:
            if progress.journey.id == jid:
                Progress.objects.get(id=progress.id).delete()
    else:
        return Response({"success": "Failure"})
    return Response({"success": "Success"})


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_completed_history(request):
    """Searches for the user's complete progress history on their quests and
    journeys.

    In the request, the only thing that is needed is for it to be authenticated.
    """
    progresses = Progress.manager.get_completed(request.user)
    response_objects = CompletedProgressSerializer(progresses, many=True).data

    return Response({"completed": response_objects})


@api_view(['GET'])
def get_streaks(request):
    """Get the current user's streak."""
    user = request.user
    response_data = {}

    try:
        streak_res = Streaks.objects.get(user=user)
        response_data['Success'] = True

        user_timezone = get_streak_timezone(request)

        today = dj_timezone.now().astimezone(user_timezone).date()

        # Check if the user's streak is broken
        if (streak_res.last_logged.astimezone(user_timezone).date() != today and
            streak_res.last_logged.astimezone(user_timezone).date() != (today - timedelta(days=1))):
            streak_res.streak = 0
            streak_res.save()
        response_data['streak'] = streak_res.streak
        response_data['longest_streak'] = streak_res.longest_streak
    except Streaks.DoesNotExist as e:
        response_data['Success'] = False
    except Exception as e:
        print("Get streaks failed.")
        print(e)

    return Response(response_data)

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_journey_progress(request, jid):
    """ endpoint for getting the progress of a builtin or user journey."""
    user = request.user
    journey = Journey.objects.filter(id=jid).first()
    if journey is not None:
        return get_builtin_journey_progress(request, user, journey)
    journey = SubmittedJourney.objects.filter(id=jid).first()
    if journey is not None:
        return get_submitted_journey_progress(request, user, journey)
    return Response({"response": "Failure"})

def get_builtin_journey_progress(request, user, journey):
    """Get the user's current journey progress

    @params: request
        Should have: user

    Link should have: jid
    """

    response_data = {
        "Success": None,
        "data": [],
        "is_complete": True
    }
    try:
        journey_quests = Progress.objects.filter(user=user, journey=journey)
        quest_ids = [quest.quest.id for quest in journey_quests]
        playlist_quest_ids = set()
        if quest_ids:
            playlist_quest_ids.update(
                Playlist_Object.objects.filter(user=user, quest_id__in=quest_ids)
                .values_list('quest_id', flat=True)
            )
            playlist_quest_ids.update(
                User_Playlist_Object.objects.filter(user=user, quest_id__in=quest_ids)
                .values_list('quest_id', flat=True)
            )
        for quest in journey_quests:
            quest_data = QuestSerializer(instance=quest.quest, context={
                'request': request}).data
            quest_data["completed"] = quest.progress == QUEST_COMPLETE
            quest_data["skipped"] = quest.progress == QUEST_SKIPPED
            if quest.progress not in QUEST_DONE:
                response_data["is_complete"] = False
            quest_data["is_playlist"] = quest.quest.id in playlist_quest_ids
            response_data["data"].append(quest_data)
        response_data["Success"] = True
    except Progress.DoesNotExist as e:
        response_data['Success'] = False
    except Exception as e:
        print("Get journey progress failed")
        print(e)
    return Response(response_data)

def get_submitted_journey_progress(request, user, journey):
    """
    Helper function that gets the progress for a submitted journey
    """
    response_data = {
        "Success": None,
        "data": [],
        "is_complete": True
    }
    try:
        journey_quests = SubmittedProgress.objects.filter(user=user, journey=journey)
        quest_ids = [quest.quest.id for quest in journey_quests]
        playlist_quest_ids = set()
        if quest_ids:
            playlist_quest_ids.update(
                Playlist_Object.objects.filter(user=user, quest_id__in=quest_ids)
                .values_list('quest_id', flat=True)
            )
            playlist_quest_ids.update(
                User_Playlist_Object.objects.filter(user=user, quest_id__in=quest_ids)
                .values_list('quest_id', flat=True)
            )
        for quest in journey_quests:
            quest_data = QuestSerializer(instance=quest.quest, context={
                'request': request}).data
            quest_data["completed"] = quest.progress == QUEST_COMPLETE
            quest_data["skipped"] = quest.progress == QUEST_SKIPPED
            if quest.progress not in QUEST_DONE:
                response_data["is_complete"] = False
            quest_data["is_playlist"] = quest.quest.id in playlist_quest_ids
            response_data["data"].append(quest_data)
        response_data["Success"] = True
    except Progress.DoesNotExist as e:
        response_data['Success'] = False
    except Exception as e:
        print("Get journey progress failed")
        print(e)
    return Response(response_data)
# @api_view(['POST'])

def start_submitted_journey(user,jid):
    # check if journey has already been started
    if SubmittedProgress.objects.filter(journey=jid, user=user):
        return

    # Quest order can start at 0 or 1 depending on how the journey was made
    order_journeyquests = list(SubmittedJourneyQuests.objects.filter(journey=jid)
                               .order_by("order").values_list("quest_id", flat=True))

    journey = SubmittedJourney.objects.get(id=jid)

    for qid in order_journeyquests:
        # qset = Progress.objects.filter(user=user, quest=quest, journey=journey)
        # if not qset:
        quest = Quest.objects.get(id=qid)
        try:
            SubmittedProgress(quest=quest, journey=journey, user=user,
                     progress=0, complete_time=None).save()
            print("Saving quests progress to be 0.")
        except:
            print("Passed on submitted progress")
            pass

def start_journey(user, jid):
    # Needs to be called when user starts journey. This populates Progress table with the quests
    # and sets their progress to 0.

    # check if journey has already been started
    if Progress.objects.filter(journey=jid, user=user):
        return

    # Quest order can start at 0 or 1 depending on how the journey was made
    order_journeyquests = list(JourneyQuests.objects.filter(journey=jid)
                               .order_by("order").values_list("quest_id", flat=True))

    journey = Journey.objects.get(id=jid)

    for qid in order_journeyquests:
        # qset = Progress.objects.filter(user=user, quest=quest, journey=journey)
        # if not qset:
        quest = Quest.objects.get(id=qid)
        try:
            Progress(quest=quest, journey=journey, user=user,
                     progress=0, complete_time=None).save()
        except Exception as e:
            print("Failed on quest progress for normal journeys. Exception is:" + str(e))
