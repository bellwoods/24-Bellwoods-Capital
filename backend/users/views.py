import hashlib
import json
import re
from smtplib import SMTPException
from datetime import datetime
from random import sample

# Django imports
from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.contrib.sites.shortcuts import get_current_site
from django.core.cache import cache
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Q, Value
from django.db.models.functions import Concat
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.encoding import force_bytes, force_str
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode
from django.views.decorators.csrf import csrf_exempt
from rest_framework import status, viewsets
# Third-party imports
from rest_framework.authtoken.models import Token
from rest_framework.authtoken.serializers import AuthTokenSerializer
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from taggit.managers import TaggableManager
from taggit.models import Tag

# App-specific imports
from journeys.serializers import *
from notifications.expo import send_push_message
from questdata.models import *
# from journeys.serializers import JourneySerializer
from users.serializers import UserMetaSerializer
from .authentication import token_expired
from .tokens import account_activation_token
from .timezones import registration_streak_timezone

User = get_user_model()




@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def create_token(sender, instance=None, created=False, **kwargs):
    if created:
        Token.objects.create(user=instance)

@receiver(pre_save, sender=settings.AUTH_USER_MODEL)
def log_out_everywhere_on_password_change(sender, instance, update_fields=None, **kwargs):
    # A password reset should also stop anyone who has an old login token
    if instance.pk is None or (update_fields is not None and "password" not in update_fields):
        return
    old_password = sender.objects.filter(pk=instance.pk).values_list("password", flat=True).first()
    if old_password is not None and old_password != instance.password:
        Token.objects.filter(user_id=instance.pk).delete()

@api_view(['GET'])
@permission_classes((IsAuthenticated,))
def is_valid_token(request):
    return Response({'valid': True})

# Older versions of the app call this before logging in. It used to reveal which usernames
# exist, so it now gives the same answer for everyone; login reports unactivated accounts.
# Remove it once those versions are no longer in use.
@api_view(['GET'])
@permission_classes([])
def is_active(request):
    name = request.GET.get('username')
    max_length = User._meta.get_field('username').max_length
    if not name or not name.strip() or len(name) > max_length:
        return Response(
            {"error": f"username is required and must not exceed {max_length} characters."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    return Response({'active': True})

@api_view(['POST'])
@permission_classes([])
def register(request):
    # Each registration sends an email, so limit how many one IP can make
    if _over_limit(f'register:ip:{_client_ip(request)}', REGISTER_IP_MAX_REQUESTS, REGISTER_IP_WINDOW_SECONDS):
        return _rate_limited_response(REGISTER_IP_WINDOW_SECONDS)
    # Coerce to str so a missing, null or non-string email is rejected below instead of crashing
    em = str(request.data.get("email") or "").strip()
    um = request.data["username"]
    phone = request.data.get("phone_number")  # Use .get() to handle missing data gracefully

    # Check if email is in a valid format
    try:
        validate_email(em)
    except DjangoValidationError:
        return Response({"response": "Please enter a valid email address."}, status=400)

    # Check if the username or email is already in use
    if User.objects.filter(username=um).exists():
        return Response({"response": "This username is already taken by another account."}, status=400)
    elif User.objects.filter(email=em).exists():
        return Response({"response": "An account is already registered with this email address."}, status=400)

    # Check if the phone number is already in use, but only if it is provided
    if phone and UserMeta.objects.filter(phone_number=phone).exists():
        return Response({"response": "An account is already registered with this phone number."}, status=400)

    # Save the account and send the activation email together: if the email can't be sent,
    # nothing is saved, so the user can sign up again with the same username and email
    # instead of being left with an inactive account they can never activate
    try:
        with transaction.atomic():
            # Create and save the user if all checks pass
            user = User.objects.create_user(
                username=um,
                email=em,
                password=request.data["password"]
            )
            user.is_active = False
            user.save()

            # Save user meta information, including phone number if provided
            UserMeta.objects.create(
                user=user,
                firstname=request.data["firstname"],
                lastname=request.data["lastname"],
                age=request.data["age"],
                sex=request.data["sex"],
                phone_number=phone if phone else None,  # Handle optional phone number
                streak_timezone=registration_streak_timezone(request),
            )

            current_site = get_current_site(request)
            mail_subject = 'Activate your Thrive account'
            message = render_to_string('email_template.html', {
                'user': user,
                'domain': current_site.domain,
                'uid': urlsafe_base64_encode(force_bytes(user.pk)),
                'token': account_activation_token.make_token(user),
            })
            to_email = em

            # Send confirmation email
            send_mail(mail_subject, message, 'bellwoodspw@gmail.com', [to_email], fail_silently=False)
    # SMTPException covers errors from the mail server; OSError covers not being able to reach it
    except (SMTPException, OSError) as e:
        print(f"Activation email to new user {um} failed: {e}")
        return Response({"response": "We couldn't send your activation email, so your account wasn't created. "
                                     "Please try again in a few minutes."},
                        status=status.HTTP_503_SERVICE_UNAVAILABLE)
    return Response({"response": 'Please confirm your email address to complete the registration'})


# Confirm user on data base, a user cannot login without this
def activate(request, uidb64, token):
    User = get_user_model()
    try:
        uid = force_str(urlsafe_base64_decode(uidb64))
        user = User.objects.get(pk=uid)
    except(TypeError, ValueError, OverflowError, User.DoesNotExist):
        user = None

    # Checks that activation token is valid
    if user is not None and account_activation_token.check_token(user, token):
        user.is_active = True
        user.save()
        return render(request, 'confirmed.html')
    else:
        return render(request, 'timeout.html')


@api_view(['GET'])
@permission_classes((IsAuthenticated,))
def get_preferred_notification_time(request):
    return Response(
        {"time": UserMeta.objects.get(user=request.user).pref_alert_time})

# Call this function with any text input - search by phone number, name, username
# This function will return a list of all users that match the search.
@api_view(['POST'])
def get_users_with_search(request):
    t = request.data["to"]

    users_in_query = set()

    # Find all users whose username's prefix matches the query text (case-insensitive).
    matching_users_username = User.objects.filter(username__istartswith=t)
    for user in matching_users_username:
        users_in_query.add(user.username)

    # Find all users whose first and last name combined has a prefix matching the query text (case-insensitive).
    matching_users_name = User.objects.annotate(
        full_name=Concat('usermeta__firstname', Value(' '), 'usermeta__lastname')
    ).filter(full_name__istartswith=t)
    for user in matching_users_name:
        users_in_query.add(user.username)

    # Find all users whose last name followed by first name has a prefix matching the query text (case-insensitive).
    matching_users_reverse_name = User.objects.annotate(
        reverse_full_name=Concat('usermeta__lastname', Value(' '), 'usermeta__firstname')
    ).filter(reverse_full_name__istartswith=t)
    for user in matching_users_reverse_name:
        users_in_query.add(user.username)

    # Find all users whose phone number's prefix matches the query text (case-insensitive).
    matching_users_phone_number = User.objects.filter(usermeta__phone_number__istartswith=t)
    for user in matching_users_phone_number:
        users_in_query.add(user.username)

    users_list = list(users_in_query)

    return Response({"response": users_list})

MAX_PHONE_NUMBERS_PER_MATCH = 1000


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def match_phone_numbers(request):
    """ Find which of the given phone numbers belong to Thrive users, in one request.
    Add Friend sends the numbers from the user's contacts; looking them up one request
    at a time was slow, and one failed request used to break the whole list (#201).

    Body: {"phone_numbers": ["4165551111", "416-555-2222", ...]}
    Returns {"matches": {"<number as sent>": "<username>"}} for the numbers that have an
    account, not counting the requesting user's own number.
    """
    phone_numbers = request.data.get("phone_numbers")
    if not isinstance(phone_numbers, list) or not all(isinstance(n, str) for n in phone_numbers):
        return Response({"error": "Send phone_numbers as a list of strings."}, status=status.HTTP_400_BAD_REQUEST)
    if len(phone_numbers) > MAX_PHONE_NUMBERS_PER_MATCH:
        return Response({"error": f"Send at most {MAX_PHONE_NUMBERS_PER_MATCH} phone numbers at a time."},
                        status=status.HTTP_400_BAD_REQUEST)

    # Numbers are stored as digits only (see set_phone_number), so match on the digits
    digits_by_number = {number: re.sub(r"\D", "", number) for number in phone_numbers}
    usernames_by_digits = dict(
        UserMeta.objects.filter(phone_number__in=set(digits_by_number.values()) - {""})
        .exclude(user=request.user)
        .values_list("phone_number", "user__username")
    )
    matches = {number: usernames_by_digits[digits]
               for number, digits in digits_by_number.items() if digits in usernames_by_digits}
    return Response({"matches": matches})

# Call this function with a username, then it will return the first and last name of the user with that username.
@api_view(['POST'])
def get_name_with_username(request):
    username = request.data["username"]

    try:
        user = User.objects.get(username=username)
        user_meta = UserMeta.objects.get(user=user)
        return Response({"response" : f"{user_meta.firstname} {user_meta.lastname}"})
    except User.DoesNotExist:
        return Response({"response" : 'No such user'}, status=404)

@api_view(['PATCH'])
@permission_classes([IsAuthenticated])
def set_username(request):
    user = request.user
    new_username = request.data.get("username", "").strip()

    if not new_username:
        return Response({"error": "Username is required."}, status=400)

    # Check if the new username already exists
    if User.objects.filter(username=new_username).exists():
        return Response({"error": "This username is already taken. Choose a different username."}, status=400)

    # Update the user's username
    old_username = user.username
    user.username = new_username
    user.save()
    user.refresh_from_db()
    update_chat_names(user, old_username)

    return Response({"message": "Username updated successfully.", "username": user.username}, status=200)

def update_chat_names(user, old_username):
    """Helper function to update the chat names in the database when a user changes their username."""
    from inbox.models import Chat

    chats = Chat.objects.filter(members=user).distinct()
    for chat in chats:
        usernames = list(chat.members.values_list("username", flat=True))
        sorted_usernames = sorted(usernames)
        regenerated_name = ", ".join(sorted_usernames)

        # If the old chat name contains the old username, we force an update
        # This also ignores chats with a custom name
        if old_username not in chat.name:
            continue

        # Otherwise, update the name to reflect new usernames
        chat.name = regenerated_name
        chat.save()

@api_view(['PATCH'])
@permission_classes([IsAuthenticated])
def set_display_name(request):
    user = request.user
    firstname = request.data.get("firstname", "").strip()
    lastname = request.data.get("lastname", "").strip()

    if not firstname or not lastname:
        return Response({"error": "Both first and last name are required."}, status=400)

    meta = UserMeta.objects.get(user=user)
    meta.firstname = firstname
    meta.lastname = lastname
    meta.save()

    return Response({
        "message": "Display name updated successfully.",
        "firstname": meta.firstname,
        "lastname": meta.lastname,
    }, status=200)

@api_view(['POST'])
@permission_classes([IsAuthenticated])
def upload_profile_picture(request):
    if 'profile_picture' not in request.FILES:
        return Response({"error": "No image was received. Choose a photo and upload it again."}, status=400)

    meta = UserMeta.objects.get(user=request.user)
    meta.profile_picture = request.FILES['profile_picture']
    meta.save()
    meta.refresh_from_db()

    return Response({
        "message": "Profile picture uploaded successfully.",
        "profile_picture": meta.profile_picture.url
    }, status=200)


@api_view(['POST'])
def send_buddy_request(request):
    # The request is always from the logged-in user; a "from" in the body is ignored
    t = request.data["to"]
    fu = request.user
    for friend in fu.buddy.all():
        if friend.username == t:
            return Response({"response" : 'Already buddy!'})
    if User.objects.filter(username=t).count() > 0:
        tu = User.objects.get(username=t)
        if tu != fu:
            if Buddy_Request.objects.filter(from_user=fu, to_user=tu):
                return Response({"response" : 'Buddy request already sent!'})

            elif Buddy_Request.objects.filter(from_user=tu, to_user=fu):
                buddy_request = Buddy_Request.objects.get(from_user=tu, to_user=fu)
                fu.buddy.add(tu)
                tu.buddy.add(fu)
                buddy_request.delete()
                return Response({"response" : 'Buddies!'})

            else:
                buddy_request = Buddy_Request(from_user=fu, to_user=tu)
                buddy_request.save()
                if tu.expo_token != "" and tu.expo_token is not None:
                    send_push_message(tu.expo_token, "You got a buddy request from " + fu.username + "!")
                return Response({"response" : 'Buddy request sent!'})
        else:
            return Response({"response" : 'Same User'})
    else:
        return Response({"response" : 'No such user'})

@api_view(['POST'])
def accept_buddy_request(request):
    # Only the recipient can accept, so "to" is always the logged-in user
    f = request.data["from"]
    fu = User.objects.get(username=f)
    tu = request.user
    buddy_request = Buddy_Request.objects.get(from_user=fu, to_user=tu)
    fu.buddy.add(tu)
    tu.buddy.add(fu)
    buddy_request.delete()
    if Buddy_Request.objects.filter(from_user=tu, to_user=fu):
        buddy_request = Buddy_Request.objects.get(from_user=tu, to_user=fu)
        buddy_request.delete()
    return Response({"response" : 'Buddy Request Accepted!'})

@api_view(['POST'])
def reject_buddy_request(request):
    # Only the recipient can reject, so "to" is always the logged-in user
    f = request.data["from"]
    fu = User.objects.get(username=f)
    tu = request.user
    buddy_request = Buddy_Request.objects.get(from_user=fu, to_user=tu)
    buddy_request.delete()
    return Response({"response" : 'Buddy Request Rejected!'})


@api_view(['POST'])
def fetch_buddy_request(request):
    # Only your own requests; a "user" in the body is ignored (#212)
    brs = Buddy_Request.objects.filter(to_user=request.user).select_related("from_user")
    buddy_requests = [br.from_user.username for br in brs]

    return Response({"requests": buddy_requests})

from django.utils.timezone import now
# The fetch time complexity of the functions below was improved with assistance from ChatGPT
@api_view(['POST'])
def fetch_buddy(request):
    # Only your own friends; a "user" in the body is ignored (#212). Friends' phone
    # numbers, ages and sex are not returned.
    buddies_qs = request.user.buddy.select_related("usermeta").all()
    buddies = []
    start_of_month = now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    for bud in buddies_qs:
        meta = getattr(bud, "usermeta", None)
        if meta:
            profile_picture = meta.profile_picture.url if getattr(meta, "profile_picture", None) else None
            firstname = meta.firstname
            lastname = meta.lastname
            level = getattr(meta, "level", None)
            interests = meta.interests.names() if hasattr(meta, 'interests') else []
            monthly_xp = getattr(meta, "monthly_xp", None)
            xp_carryover = getattr(meta, "xp_carryover", None)
            last_month_xp = getattr(meta, "last_month_xp", None)
            last_reset = getattr(meta, "last_reset", None)
            level_xp_requirement = meta.get_level_xp_requirement() if hasattr(meta, 'get_level_xp_requirement') else None
        else:
            profile_picture = None
            firstname = bud.first_name or ""
            lastname = bud.last_name or ""
            level = None
            interests = []
            monthly_xp = None
            last_month_xp = None
            last_reset = None
            xp_carryover = None
            level_xp_requirement = None
        buddies.append({
            "username": bud.username,
            "firstname": firstname,
            "lastname": lastname,
            "profile_picture": profile_picture,
            "level": level,
            "interests": interests,
            "monthly_xp" : monthly_xp,
            "last_month_xp": last_month_xp,
            "last_reset" : last_reset,
            "xp_carryover": xp_carryover,
            "level_xp_requirement": level_xp_requirement,
        })
    return Response({"requests": buddies})


@api_view(['POST'])
def fetch_buddy_by_username(request):
    # Whether buddy_username is one of your own friends; a "username" in the body is
    # ignored (#212)
    buddy_username = request.data.get("buddy_username")
    if not buddy_username:
        return Response({"is_buddy": False})
    is_buddy = request.user.buddy.filter(username=buddy_username).exists()
    return Response({"is_buddy": is_buddy})


@api_view(['POST'])
def fetch_all_users(request):
    # Other users' phone numbers, ages and sex are not returned (#212)
    try:
        users = User.objects.select_related("usermeta").all()
        all_users = []
        print("Fetched users from DB:", users)
        for user in users:
            meta = getattr(user, "usermeta", None)
            
            if meta:
                profile_picture = meta.profile_picture.url if getattr(meta, "profile_picture", None) else None
                firstname = meta.firstname
                lastname = meta.lastname
                level = getattr(meta, "level", None)
                interests = meta.interests.names() if hasattr(meta, "interests") else []
                xp_carryover = getattr(meta, "xp_carryover", None)
                monthly_xp = getattr(meta, "monthly_xp", None)
                last_month_xp = getattr(meta, "last_month_xp", None)
                level_xp_requirement = meta.get_level_xp_requirement() if hasattr(meta, "get_level_xp_requirement") else None
            else:
                profile_picture = None
                firstname = user.first_name or ""
                lastname = user.last_name or ""
                level = None
                interests = []
                monthly_xp = None
                last_month_xp = None
                xp_carryover = None
                level_xp_requirement = None

            all_users.append({
                "username": user.username,
                "firstname": firstname,
                "lastname": lastname,
                "profile_picture": profile_picture,
                "level": level,
                "interests": interests,
                "monthly_xp" : monthly_xp,
                "xp_carryover": xp_carryover,
                "last_month_xp": last_month_xp,
                "level_xp_requirement": level_xp_requirement,
            })
        
        return Response({"users": all_users})
    except Exception as e:
        print("fetch_all_users error:", str(e))
        return Response({"users": [], "error": "We couldn't load account information because the service is temporarily unavailable. Please try again later."}, status=500)


@api_view(['POST'])
def fetch_user_by_username(request):
    try:
        username = request.data.get("username")
        if not username:
            return Response({"error": "Enter a username to find an account."}, status=400)
        user = User.objects.filter(username=username).first()
        if not user:
            return Response({"error": "No account matches this username. Check the spelling and try again."}, status=404)
        meta = UserMeta.objects.filter(user=user).first()
        if meta:
            profile_picture = meta.profile_picture.url if getattr(meta, "profile_picture", None) else None
            firstname = meta.firstname
            lastname = meta.lastname
            level = getattr(meta, "level", None)
            xp_carryover = getattr(meta, "xp_carryover", None)
            level_xp_requirement = meta.get_level_xp_requirement() if hasattr(meta, "get_level_xp_requirement") else None
        else:
            profile_picture = None
            firstname = user.first_name or ""
            lastname = user.last_name or ""
            level = None
            xp_carryover = None
            level_xp_requirement = None
        user_data = {
            "username": user.username,
            "firstname": firstname,
            "lastname": lastname,
            "profile_picture": profile_picture,
            "level": level,
            "xp_carryover": xp_carryover,
            "level_xp_requirement": level_xp_requirement,
        }
        return Response({"user": user_data})
    except Exception as e:
        print("fetch_user_by_username error:", str(e))
        return Response({"user": None, "error": "We couldn't load account information because the service is temporarily unavailable. Please try again later."}, status=500)


@api_view(['POST'])
@permission_classes((IsAuthenticated,))
def set_preferred_notification_time(request):
    meta = UserMeta.objects.get(user=request.user)
    meta.pref_alert_time = datetime.strptime(request.data["time"],
                                             "%H:%M:%S").time()
    meta.save()
    return Response({"time": meta.pref_alert_time})

# Set the user's phone number
@api_view(['POST'])
@permission_classes([IsAuthenticated])
def set_phone_number(request):
    meta = UserMeta.objects.get(user=request.user)

    # Validate the input
    phone_number = request.data.get("phone_number", None)
    if not phone_number:
        return Response({"error": "Phone number is required."}, status=status.HTTP_400_BAD_REQUEST)

    # Keep the number as a string, so a leading zero isn't lost
    phone_number = str(phone_number).strip()
    if not (phone_number.isascii() and phone_number.isdigit() and len(phone_number) <= 15):
        return Response({"error": "Phone number must be up to 15 digits. Enter digits only and try again."}, status=status.HTTP_400_BAD_REQUEST)

    meta.phone_number = phone_number
    meta.save()

    return Response({"message": "Phone number updated successfully.", "phone_number": meta.phone_number}, status=status.HTTP_200_OK)

@api_view(['GET'])
@permission_classes((IsAuthenticated,))
def get_user_meta(request):
    # Accounts without a profile (e.g. made with createsuperuser) get a JSON 404 rather than an HTML 500 page
    meta = get_object_or_404(UserMeta, user=request.user)

    serializer = UserMetaSerializer(instance=meta, context={'request': request})
    return Response(serializer.data)


# @api_view(['GET'])
# @permission_classes((IsAuthenticated,))
# def set_user_meta(request):
#     meta = UserMeta.objects.get(user=request.user)
#
#     serializer = UserMetaSerializer(instance=meta)
#     return Response(serializer.data)


@api_view(['GET'])
@permission_classes((IsAuthenticated,))
def is_admin(request):
    return Response({"status": request.user.is_staff})

@api_view(['POST', 'DELETE'])
@permission_classes((IsAuthenticated,))
def active_journeys(request, jid):
    user = request.user
    # First search for a builtin journey and then user journey.
    journey = Journey.objects.filter(id=jid).first()
    if journey is not None:
        print("ACTIVATING A BUILTIN JOURNEY")
        return active_builtjourney(request, user, jid, journey)
    journey = SubmittedJourney.objects.filter(id=jid).first()
    if journey is not None:
        print("ACTIVATING A USER JOURNEY")
        return active_subjourney(request, user, jid, journey)
    print("FAILED TO ACTIVATE ANY JOURNEYS")
    return Response({"response": "Failure"})


def active_builtjourney(request,user, jid, journey):
    """Helper method for the active_journeys endpoint which handles the builtin
    journeys."""
    if request.method == "POST":
        from progress.views import start_journey
        start_journey(user,jid)
        user.active_journeys.add(journey)
        return Response({"response": "Success"})
    elif request.method == "DELETE":
        user.active_journeys.remove(journey)
        return Response({"response": "Success"})

def active_subjourney(request, user, jid, journey):
    """ Helper method for the active_journeys endpoint which handles the user
    generated journeys."""
    if request.method == "POST":
        from progress.views import start_submitted_journey
        start_submitted_journey(user,jid)
        user.active_subjourneys.add(journey)
        return Response({"response": "Success"})
    elif request.method == "DELETE":
        user.active_subjourneys.remove(journey)
        return Response({"response": "Success"})

@api_view(['GET'])
@permission_classes((IsAuthenticated,))
def get_active_journeys(request):
    user = request.user
    if request.method == "GET":
        lst = user.active_journeys.all()
        print("number of journeys user has active:" + str(len(lst)))
        jsonObj = []
        for j in lst:
            data = JourneySerializer(instance=j, context={'request': request}).data
            quests = [jq.quest for jq in JourneyQuests.objects.filter(journey=j).order_by("order")]
            Qserializer = QuestSerializer(quests, many=True, context={'request': request})
            data['quests'] = Qserializer.data
            jsonObj.append(data)
        lst = user.active_subjourneys.all()
        print("number of submitted journeys user has active:" + str(len(lst)))
        for j in lst:
            data = SubmittedJourneySerializer(instance=j, context={'request': request}).data
            # Quest order can start at 0 or 1 depending on how the journey was made
            quests = [jq.quest for jq in SubmittedJourneyQuests.objects.filter(journey=j).order_by("order")]
            Qserializer = QuestSerializer(quests, many=True, context={'request': request})
            data['quests'] = Qserializer.data
            print(str(data))
            jsonObj.append(data)
        #print(str(jsonObj))
        return Response(jsonObj)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_random_non_buddy(request):
    """Searches for a random user that is not a buddy of the requesting user
    and responds the username for that user.

    The purpose of this is to allow for the random matching of accountability
    buddies without giving any user access to all user data.
    """
    related_users = [request.user] + list(request.user.buddy.all())
    non_buddy_usernames = User.objects.exclude(username__in=related_users) \
                                      .values_list('username', flat=True)

    if not non_buddy_usernames.exists():
        # There are no users who are not buddies with this user
        return Response({"details": "No random buddy match."})

    # Take a random username from this list, as it is non-empty
    random_match = sample(list(non_buddy_usernames), 1).pop()
    return Response({"username": random_match})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def set_expo_token(request):
    user = request.user

    user.expo_token = request.data["expo_token"]
    user.save()
    response = {
            "details": "Expo token added to table!"
        }

    return Response(response, status=200)

@api_view(['POST'])
@permission_classes([IsAuthenticated])
def remove_buddy(request):
    try:
        to_remove = User.objects.get(username=request.data["to_remove"])
        request.user.buddy.remove(to_remove)
        to_remove.buddy.remove(request.user)
        return Response({"response": "Buddy removed successfully."}, status=200)
    except User.DoesNotExist:
        return Response({"response": "The user you are trying to remove does not exist."}, status=404)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def get_profile(request):
    """ Return the quests the requesting user is allowed to see on another user's profile.
    The user themself and their buddies see quests shared with everyone or with friends.
    Anyone else only sees quests shared with everyone that staff have approved in the Django
    admin, so unreviewed quests aren't shown to strangers. Private quests are never shown.
    """
    username = request.data.get("username")
    if not username:
        return Response({"response": "Enter a username to find an account."}, status=400)

    # Match quests on created_by rather than the stored user_name, which goes stale when a user changes their username
    owner = get_object_or_404(User, username=username)

    if request.user == owner or request.user.buddy.filter(pk=owner.pk).exists():
        visible = Q(access__in=[AccessibleBy.EVERYONE, AccessibleBy.FRIENDS])
    else:
        visible = Q(access=AccessibleBy.EVERYONE, approved=True)

    queryset = SubmittedQuest.objects.filter(visible, created_by=owner)
    public_quests = ProfileQuestSerializer(queryset, many=True).data
    return Response({"public_quests": public_quests}, status=200)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_coins(request):
    try:
        usermeta = UserMeta.objects.get(user=request.user)
        return Response({"coins": usermeta.coins}, status=200)
    except UserMeta.DoesNotExist:
        return Response({"response": "user's meta doesnt exist for some reason"}, 400)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_user_interests(request):
    """ Return the list of interests currently held by this user.
    """
    # Obtain the user's meta and return the values held in the interest attribute
    meta = UserMeta.objects.get(user=request.user)
    meta_data = UserMetaSerializer(instance=meta).data
    return Response(meta_data["interests"])

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def playlist(request):
    # Get the playlist for the authenticated user
    user = request.user

    playlist = Playlist_Object.objects.filter(user=user)
    lst = []
    for playlist_object in playlist:
        data = QuestSerializer(instance=playlist_object.quest, context={'request': request}).data
        data['loop'] = playlist_object.loop
        data['time_added'] = playlist_object.time_added
        data['is_user_quest'] = False
        data['is_shared'] = False
        data['is_playlist'] = True
        lst.append(data)
    user_playlist = User_Playlist_Object.objects.filter(user=user)
    for user_playlist_object in user_playlist:
        data = SubmittedPlaylistQuestSerializer(instance=user_playlist_object.quest, context={'request': request}).data
        data['loop'] = user_playlist_object.loop
        data['time_added'] = user_playlist_object.time_added
        data['video'] = ''
        data['tags'] = []
        data['is_user_quest'] = True
        data['is_shared'] = user_playlist_object.quest.is_shared
        data['is_playlist'] = True
        lst.append(data)
    return Response(lst)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def add_user_quest_to_playlist(request, quest_id):
    user = request.user
    quest = get_object_or_404(Quest, id=quest_id)
    playlist = Playlist_Object.objects.filter(user=user)
    for playlist_object in playlist:
        if playlist_object.quest == quest:
            return Response({"error": "You have already added this to your playlist."})
    Playlist_Object(user=request.user, quest=quest, time_added=datetime.now(), loop=1).save()
    return Response({"Sucess": "sucessfully added"})

@api_view(['POST'])
@permission_classes([IsAuthenticated])
def add_user_submitted_quest_to_playlist(request, quest_id):
    user = request.user
    quest = get_object_or_404(SubmittedQuest, id=quest_id)
    playlist = User_Playlist_Object.objects.filter(user=user)
    for playlist_object in playlist:
        if playlist_object.quest == quest:
            return Response({"error": "You have already added this to your playlist."})
    User_Playlist_Object(user=request.user, quest=quest, time_added=datetime.now(), loop=1).save()
    return Response({"Success": "successfully added"})

@api_view(['DELETE'])
@permission_classes([IsAuthenticated])
def delete_playlist_quest(request, quest_id):

    user = request.user
    body_unicode = request.body.decode('utf-8')
    body = json.loads(body_unicode)
    is_user_quest = body['is_user_quest']
    if is_user_quest:
        quest = get_object_or_404(SubmittedQuest, id=quest_id)
        playlist = User_Playlist_Object.objects.filter(user=user)
    else:
        quest = get_object_or_404(Quest, id=quest_id)
        playlist = Playlist_Object.objects.filter(user=user)


    for playlist_object in playlist:
        if playlist_object.quest == quest:
            # playlist_object.loop -= 1
            # playlist_object.save()
            # if playlist_object.loop <= 0:
            playlist_object.delete()
            return Response({"Sucess: sucessfully deleted"})
    return Response({"error": "This quest is no longer in your playlist. Refresh your playlist to see the latest items."})


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def journey_playlist(request):
    user = request.user
    journey_playlist = Journey_Playlist_Object.objects.filter(user=user)
    lst = []
    for playlist_object in journey_playlist:
        data = JourneySerializer(instance=playlist_object.journey, context={'request': request}).data
        data['loop'] = playlist_object.loop
        data['time_added'] = playlist_object.time_added
        lst.append(data)
    return Response(lst)

@api_view(['POST'])
@permission_classes([IsAuthenticated])
def add_user_journey_to_playlist(request, journey_id):
    user = request.user
    journey = get_object_or_404(Journey, id=journey_id)
    playlist = Journey_Playlist_Object.objects.filter(user=user)
    for playlist_object in playlist:
        if playlist_object.journey == journey:
            return Response({"error": "You have already added this journey to your playlist."})
    Journey_Playlist_Object(user=user, journey=journey, time_added=datetime.now(), loop=1).save()
    return Response({"success": "Journey added to playlist"})

@api_view(['DELETE'])
@permission_classes([IsAuthenticated])
def delete_playlist_journey(request, journey_id):
    user = request.user
    journey = get_object_or_404(Journey, id=journey_id)
    playlist = Journey_Playlist_Object.objects.filter(user=user)
    for playlist_object in playlist:
        if playlist_object.journey == journey:
            playlist_object.delete()
            return Response({"success": "Journey removed from playlist"})
    return Response({"error": "This journey is no longer in your playlist. Refresh your playlist to see the latest items."})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def add_shared_user_quest(request, quest_id):
    user = request.user
    quest = get_object_or_404(SubmittedQuest, id=quest_id)
    if SubmittedQuest.objects.filter(name=quest.name, user_name=user.username).count() > 0:
        return Response({"error": "Quest already in user's submitted quests"})
    try:
        media = quest.media
    except ValueError:
        media = None
    shared_quest = SubmittedQuest(
        name=quest.name,
        description=quest.description,
        journey=quest.journey,
        order=quest.order,
        media=media,
        instructions=quest.instructions,
        explanation=quest.explanation,
        survey_question=quest.survey_question,
        estimated_time=quest.estimated_time,
        difficulty=quest.difficulty,
        approved=False,
        for_main=False,
        email=user.email,
        user_name=user.username,
        numeric_description=quest.numeric_description,
        numeric_unit=quest.numeric_unit,
        is_shared=True,
        created_by=user,
        access=quest.access,
        type=quest.type
    )

    try:
        shared_quest.save()
        return Response({"success": "successfully added"})
    except Exception as e:
        print(f"Error saving shared quest: {str(e)}")
        return Response({"error": "We couldn't add this shared quest to your Received Quests. Please try again later."})


@api_view(['DELETE'])
@permission_classes([IsAuthenticated])
def delete_user_submitted_quest(request, quest_id):
    user = request.user
    quest = get_object_or_404(SubmittedQuest, id=quest_id)
    if quest.user_name == user.username:
        quest.delete()
        return Response({"response": "Sucessfully deleted"})
    return Response({"response": "Unsuccessful. Quest does not belong to user."})

@api_view(['DELETE'])
@permission_classes([IsAuthenticated])
def delete_user_submitted_journey(request, journey_id):
    user = request.user
    journey = get_object_or_404(SubmittedJourney, id=journey_id)
    if journey.user_name == user.username:
        journey.delete()
        return Response({"response": "Sucessfully deleted"})
    return Response({"response": "Unsuccessful. Quest does not belong to user."})


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_user_email(request):
    """ Return this user's email.
    """
    try:
        user_email = request.user.email
        return Response({"email": user_email})
    except Exception as e:
        raise Exception("FAILED TO GET EMAIL REASON:" + str(e))
        return Response({"success": "Failure"})


# Password reset rate limits
RESET_EMAIL_COOLDOWN_SECONDS = 60     # min time between reset emails to the same address (60 sec)
RESET_IP_MAX_REQUESTS = 5             # max reset requests per IP...
RESET_IP_WINDOW_SECONDS = 60 * 60     # ...within this window (1hr)


def _client_ip(request):
    # On Heroku, the router appends the real client IP as the last X-Forwarded-For entry
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR')
    if forwarded:
        return forwarded.split(',')[-1].strip()
    return request.META.get('REMOTE_ADDR', '')


def _rate_limited_response(retry_after):
    response = JsonResponse({'response': 'RateLimited', 'retry_after': retry_after}, status=429)
    response['Retry-After'] = str(retry_after)
    return response


def _over_limit(key, max_requests, window_seconds):
    """Count one request against key and return True once there are more than
    max_requests within window_seconds."""
    cache.add(key, 0, window_seconds)
    return cache.incr(key) > max_requests


LOGIN_IP_MAX_FAILURES = 20            # max failed logins per IP...
LOGIN_USER_MAX_FAILURES = 10          # ...or per username, so guessing one account from many IPs is limited too...
LOGIN_WINDOW_SECONDS = 15 * 60        # ...within this window (15 min)
REGISTER_IP_MAX_REQUESTS = 10         # max registrations per IP...
REGISTER_IP_WINDOW_SECONDS = 60 * 60  # ...within this window (1hr)


@api_view(['POST'])
@permission_classes([])
# No authentication, so an old or expired token sent along can't stop someone logging in
@authentication_classes([])
def login(request):
    username = str(request.data.get('username') or '').strip()
    ip_key = f'login:ip:{_client_ip(request)}'
    user_key = f'login:user:{hashlib.sha256(username.lower().encode()).hexdigest()}'
    if cache.get(ip_key, 0) >= LOGIN_IP_MAX_FAILURES or cache.get(user_key, 0) >= LOGIN_USER_MAX_FAILURES:
        return _rate_limited_response(LOGIN_WINDOW_SECONDS)

    serializer = AuthTokenSerializer(data=request.data, context={'request': request})
    if not serializer.is_valid():
        # Only failed attempts count towards the limits
        _over_limit(ip_key, LOGIN_IP_MAX_FAILURES, LOGIN_WINDOW_SECONDS)
        _over_limit(user_key, LOGIN_USER_MAX_FAILURES, LOGIN_WINDOW_SECONDS)
        # Django refuses to log in inactive users. Say why only when the password is right,
        # so this can't be used to check which usernames exist.
        user = User.objects.filter(username=username).first()
        if user and not user.is_active and user.check_password(request.data.get('password') or ''):
            return Response({'response': 'NotActivated'}, status=status.HTTP_400_BAD_REQUEST)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    user = serializer.validated_data['user']
    token, _ = Token.objects.get_or_create(user=user)
    if token_expired(token):
        token.delete()
        token = Token.objects.create(user=user)
    return Response({'token': token.key})


@api_view(['POST'])
def logout(request):
    # Delete the token on the server, so it stops working even if a copy was kept somewhere
    request.auth.delete()
    return Response({'response': 'Logged out'})


@csrf_exempt
def reset_password(request):
    if request.method == 'POST':
        data = json.loads(request.body)
        email = data.get('email')
        if not email:
            return JsonResponse({'response': 'Unsuccessful'}, status=400)

        # Limit total requests per IP (counts requests for emails without an account too,
        # so attackers can't quickly check which emails are registered)
        ip_key = f'reset_password:ip:{_client_ip(request)}'
        cache.add(ip_key, 0, RESET_IP_WINDOW_SECONDS)
        if cache.incr(ip_key) > RESET_IP_MAX_REQUESTS:
            return _rate_limited_response(RESET_IP_WINDOW_SECONDS)

        # Only one reset request per address per cooldown, whether or not it has an account,
        # so the cooldown doesn't reveal which emails are registered.
        # cache.add returns False if the key already exists
        email_hash = hashlib.sha256(email.strip().lower().encode()).hexdigest()
        email_key = f'reset_password:email:{email_hash}'
        if not cache.add(email_key, True, RESET_EMAIL_COOLDOWN_SECONDS):
            return _rate_limited_response(RESET_EMAIL_COOLDOWN_SECONDS)

        # Find the user by email. Unknown emails get the same response as registered ones,
        # so this endpoint can't be used to check who has an account.
        try:
            user = User.objects.get(email=email)
        except User.DoesNotExist:
            return JsonResponse({'response': 'Successful'})

        # Generate a password reset token
        token = default_token_generator.make_token(user)
        uidb64 = urlsafe_base64_encode(force_bytes(user.pk))

        # Send email with password reset link
        # Link back to the server that received the request (dev, prod or local), since the
        # token only works against that server's database
        reset_link = request.build_absolute_uri(reverse('password_reset_confirm', args=[uidb64, token]))
        send_mail(
            'Password Reset',
            f'''
            Hello {user.username},

            You are receiving this email because there has been an attempt to reset your Thrive account password. 
            If you requested this, please click the link below to reset your password. Otherwise, you may safely ignore this email. 
            {reset_link}

            Thank you for using our app! 

            Sincerely,
            The Bellwoods team

            ''',
            '',
            [user.email],
            fail_silently=False,
        )

        return JsonResponse({'response': 'Successful'})

    return JsonResponse({'response': 'Unsuccessful'})


"""
Helper function to delete a user from the database and all related data.
Used by both internal and external delete user endpoints.
"""
def _delete_user_and_related_data(user):
    # Delete the user's submitted quests and journeys (which isn't connected to the user table)
    SubmittedQuest.objects.filter(user_name=user.username).delete()
    SubmittedJourney.objects.filter(user_name=user.username).delete()
    # Delete the user from the User table, which cascades to all other tables using user id
    user.delete()


"""
Delete the user from the database. This action is irreversible as it removes all user
data from the database, with the exception of the user created quests that have been
approved, and the messages sent by the user to keep chat for the other users intact.
"""
@api_view(['DELETE'])
@permission_classes([IsAuthenticated])
def delete_user(request):
    user = request.user
    _delete_user_and_related_data(user)
    return Response({"response": "User deleted successfully."}, status=200)


def delete_user_page(request):
    # template is under users
    return render(request, 'delete_user.html')


"""
Endpoint responsible for sending an email to the user with a link to confirm the deletion of their account
after their username has been provided through the delete user page.
"""
@api_view(['POST'])
@permission_classes([])
def external_delete_user(request):
    data = json.loads(request.body)
    username = data.get('username')
    user = get_object_or_404(User, username=username)

    current_site = get_current_site(request)

    # Generate a delete token
    token = default_token_generator.make_token(user)
    uidb64 = urlsafe_base64_encode(force_bytes(user.pk))
    send_mail(
        'Delete Thrive Account',
        f'''
        Hello {user.username},

        You are receiving this email because there is an attempt to delete your Thrive account. 
        If you requested this, please click the link below to permanently delete your account. Otherwise, you may safely ignore this email. 
        PLEASE NOTE: Clicking this link will permanently delete your account and all associated data. Only click this link if you are sure you want to delete your account. 
        https://{current_site.domain}/api/auth/delete/{uidb64}/{token}/

        Thanks for using our app! 

        The Bellwoods team

        ''',
        '',
        [user.email],
        fail_silently=False,
    )
    return JsonResponse({'response': 'Successful'})


"""
Endpoint that is hit when the user clicks the link in the email to confirm the deletion of their account.
This endpoint deletes the user from the database and all related data.
This action is irreversible, as outlined in the email sent to the user.
"""
def confirm_delete(request, uidb64, token):
    User = get_user_model()
    try:
        uid = force_str(urlsafe_base64_decode(uidb64))
        user = User.objects.get(pk=uid)
    except(TypeError, ValueError, OverflowError, User.DoesNotExist):
        user = None

    # Checks that activation token is valid
    if user is not None and default_token_generator.check_token(user, token):
        _delete_user_and_related_data(user)
        return render(request, 'successfully_deleted.html')
    else:
        return render(request, 'expired.html')


"""
Endpoint to send a confirmation email to the user when they request to change their email address.
This email contains a link that the user must click to confirm the change of their email address.
This endpoint will update the pending email field in the UserMeta model.
"""
@api_view(['POST'])
@permission_classes([IsAuthenticated])
def request_email_change(request):
    user = request.user
    new_email = str(request.data.get('new_email') or '').strip()

    if not new_email:
        return Response({"error": "Please enter a new email address."}, status=400)

    # Check if email is in a valid form
    try:
        validate_email(new_email)
    except DjangoValidationError:
        return Response({"error": "Please enter a valid email address."}, status=400)

    # Check if the new email is already in use
    if User.objects.filter(email=new_email).exists():
        return Response({"error": "This email is already in use. Use a different email address or sign in to the existing account."}, status=400)

    # Update the pending email in UserMeta
    user_meta = UserMeta.objects.get(user=user)
    user_meta.pending_email = new_email
    user_meta.save()

    current_site = get_current_site(request)
    token = default_token_generator.make_token(user)
    uidb64 = urlsafe_base64_encode(force_bytes(user.pk))

    send_mail(
        'Confirm Email Change',
        f'''
        Hello {user.username},

        You are receiving this email because you requested to change your Thrive account email. 
        If you requested this, please click the link below to confirm the change. Otherwise, you may safely ignore this email. 
        https://{current_site.domain}/api/auth/confirm-email-change/{uidb64}/{token}/

        Thanks for using our app! 

        The Bellwoods team

        ''',
        '',
        [new_email],
        fail_silently=False,
    )

    return Response({"message": "Confirmation email sent."})

"""
Endpoint to confirm the email change when the user clicks the link in the confirmation email.
This endpoint updates the user's email address to the pending email address stored in UserMeta.
The pending email is then cleared to prevent further changes until the next request.
"""
def confirm_email_change(request, uidb64, token):
    User = get_user_model()
    try:
        uid = force_str(urlsafe_base64_decode(uidb64))
        user = User.objects.get(pk=uid)
    except(TypeError, ValueError, OverflowError, User.DoesNotExist):
        user = None

    # Checks that activation token is valid
    if user is not None and default_token_generator.check_token(user, token):
        user_meta = UserMeta.objects.get(user=user)
        new_email = user_meta.pending_email

        if new_email:
            user.email = new_email
            user.save()
            user_meta.pending_email = ''
            user_meta.save()
            return render(request, 'email_change_success.html')
        else:
            return render(request, 'expired_confirm.html')
    else:
        return render(request, 'expired_confirm.html')

"""
Endpoint to create or update the user's bio.
"""
@api_view(['POST'])
@permission_classes([IsAuthenticated])
def set_user_bio(request):
    # haven't tested this because my backend is not working
    # however, the follow is simple so it should work: 
    # 1. get the user
    # 2. get the bio 
    # 3. update the bio
    # 4. save the bio
    user = request.user
    bio = request.data.get('bio', '').strip()
    meta = UserMeta.objects.get(user=user)
    meta.bio = bio
    meta.save()
    return Response({"message": "bio updated"})
