from django.test import TestCase, RequestFactory, TransactionTestCase
from .views import *
from .models import *
from journeys.models import Quest, Journey
from django.urls import reverse
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient, force_authenticate

# Create your tests here.
class UserTestCase(TestCase):
    """This is a test class for functions of the User model.

    Additonally, the tutorial I am following to create the tests is this:
    https://docs.djangoproject.com/en/4.1/topics/testing/advanced/#django.test.RequestFactory
    """
    client: APIClient
    factory: RequestFactory
    user: User

    def setUp(self) -> None:
        self.client = APIClient()
        self.factory = RequestFactory()

        # Create a test user with UserMeta data
        self.user = User.objects.create_user(
            username='username',
            email='test.email@gmail.com',
            password='p@$$w0rd'
        )
        self.user_meta = UserMeta.objects.create(
            user=self.user,
            firstname='firstName',
            lastname='lastName',
            age=20,
            phone_number='1234567'

        )

        # Authenticate the client
        self.client.login(username='username', password='p@$$w0rd')
        token, _ = Token.objects.get_or_create(user=self.user)
        self.client.credentials(HTTP_AUTHORIZATION='Token ' + token.key)

    # Test user registration
    def test_registration(self) -> None:
        # Data for the test user.
        data = {
            'firstname': 'hank',
            'lastname': 'hank',
            'username': 'awesomepossumguy',
            'email': 'theemail.email@gmail.com',
            'password': 'p@$$w0rd',
            'age': '23',
            'sex': 'M'
        }

        # Create a request
        request = self.factory.post(path='/register/', data=data, content_type='application/json')

        # Create a response
        response = register(request)

        # Check if the function passes
        self.assertEqual(response.status_code, 200)

        try:
            # Try and see if the user exists
            self.user = User.objects.get(username='awesomepossumguy')

            # Check if the user does exist
            self.assertIsNotNone(self.user)

            # Call the test case for user_meta, because I need it to run after creating a user.
            self.test_login()

        except Exception as e:
            # Print the error stack if the registration fails.
            print(e)
            assert False


    # Test the login feature.
    def test_login(self) -> None:
        """Test login function."""
        # Use the client to send a login request.
        # response = self.client.post(path='/login/', data={'username': 'username', 'password': 'p@$$w0rd'},
        #             HTTP_ACCEPT='application/json', content_type='application/json')

        response = self.client.login(username='username', password='p@$$w0rd')


        # See if we have the correct user.
        # I used this stack overflow post for help:
        # https://stackoverflow.com/questions/5660952/test-that-user-was-logged-in-successfully/6013115#6013115
        self.assertTrue(int(self.client.session['_auth_user_id']), self.user.id)

        # Check the response code
        self.assertTrue(response)

        # In order to run tests for the other classes that require the authorization header,
        # I have to get the authorization token, and set the header manually.
        # I followed this tutorial to implement the lines below:
        # https://www.django-rest-framework.org/api-guide/testing/
        token = Token.objects.get(user__username=self.user.username)
        self.client.credentials(HTTP_AUTHORIZATION='Token '+token.key)


    # Test user meta returns properly
    def test_get_user_meta(self) -> None:
        """Test whether we can get user meta data."""
        # The main purpose of this test is to see if I can pass the django authentication framework.

        # call the get user meta function. I used these sources to help me use the reverse function:
        # https://stackoverflow.com/questions/70284189/how-to-use-django-test-self-client-get-to-get-user-detail-with-url-like-this-us
        # https://docs.djangoproject.com/en/4.1/ref/urlresolvers/
        url = reverse(viewname="api-user-set-notification-time")

        # Check if the client is authenticated.
        self.assertTrue(int(self.client.session['_auth_user_id']), self.user.id)

        # Ask for user meta
        response = self.client.get(path=url, HTTP_ACCEPT='application/json',
                    content_type='application/json')

        # Check if the function passes
        self.assertEqual(response.status_code, 200)


    def test_get_active_journeys(self) -> None:
        """Test whether we the function get_active_journeys returns a 200 response."""
        url = reverse(viewname="api-get-active-journeys")

        response = self.client.get(path=url)

        # Check if the function passes without errors
        self.assertEqual(response.status_code, 200)

    def test_login(self):
        """Test user login API."""
        response = self.client.post(reverse('api-user-login'), {
            'username': 'username',
            'password': 'p@$$w0rd'
        }, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertIn('token', response.data)

    def test_get_user_meta(self):
        """Test fetching user meta data."""
        response = self.client.get(reverse('api-user-set-notification-time'), format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['firstname'], 'firstName')
        self.assertEqual(response.data['lastname'], 'lastName')

    def test_set_phone_number(self):
        """Test setting a phone number for the user."""
        data = {'phone_number': '9876543'}
        response = self.client.post(reverse('set-phone-number'), data=data, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['phone_number'], '9876543')
        self.user_meta.refresh_from_db()
        self.assertEqual(self.user_meta.phone_number, '9876543')

    def test_fuzzy_query_by_name(self):
        """Test querying users by full name."""
        data = {"to": "firstName lastName"}
        response = self.client.post(reverse('get-users-with-search'), data=data, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertIn('username', response.data['response'])

    def test_fuzzy_query_partial_name(self):
        """Test querying users with partial name match."""
        data = {"to": "first"}
        response = self.client.post(reverse('get-users-with-search'), data=data, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertIn('username', response.data['response'])

    def test_fuzzy_query_by_username(self):
        """Test querying users by partial username."""
        data = {"to": "user"}
        response = self.client.post(reverse('get-users-with-search'), data=data, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertIn('username', response.data['response'])

    def test_fuzzy_query_by_phone_number(self):
        """Test querying users by phone number."""
        data = {"to": "1234"}
        response = self.client.post(reverse('get-users-with-search'), data=data, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertIn('username', response.data['response'])

    def test_invalid_query(self):
        """Test querying with data that matches no users."""
        data = {"to": "nonexistent"}
        response = self.client.post(reverse('get-users-with-search'), data=data, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data['response']), 0)


        data = {"to": "use"}
        request = self.factory.post(path='/get-users-with-search/', data=data, content_type='application/json')
        force_authenticate(request, user=self.user)
        response = get_users_with_search(request=request)
        self.assertEqual(len(response.data['response']), 1)
        self.assertIn("username", response.data['response'][0])

    def test_delete_user(self):
        """Test user deletion API."""
        response = self.client.delete(reverse('api-delete-user'), format='json')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(username='username').exists())

    def test_get_active_journeys(self):
        """Test fetching active journeys for the user."""
        response = self.client.get(reverse('api-get-active-journeys'), format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual([], response.data) # Should have no active journeys

    def test_get_user_email(self):
        """Test fetching user email."""
        response = self.client.get(reverse('api-get-user-email'), format='json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['email'], 'test.email@gmail.com')

    def test_start_journey(self):
        """ Test starting a journey."""

        # Create test quest 1
        quest_1 = Quest.objects.create(name="Test Quest 1", description="Test Quest 1 Description")
        quest_1.save()

        # Create test quest 2
        quest_2 = Quest.objects.create(name="Test Quest 1", description="Test Quest 1 Description")
        quest_2.save()

        # Create a test journey with the two quests
        journey = Journey.objects.create(name="Test Journey", description="Test Journey Description")
        journey.save()

        # Add quest 1 to journey
        journeyQuests = JourneyQuests.objects.create(journey_id=journey.pk, quest_id=quest_1.pk, order=1)
        journeyQuests.save()

        # Add quest 2 to journey
        journeyQuests = JourneyQuests.objects.create(journey_id=journey.pk, quest_id=quest_2.pk, order=2)
        journeyQuests.save()

        assert(self.user.active_journeys.count() == 0)
        url = reverse(viewname="api-active-journeys", kwargs={'jid':journey.pk})
        response = self.client.post(url)

        assert(self.user.active_journeys.count() == 1)

        assert(self.user.active_journeys.get() == journey)

        url = reverse(viewname="api-get-active-journeys")
        response = self.client.get(url)
        assert(len(response.data) == 1)

    def test_get_user_meta_without_profile_returns_json(self):
        """An account with no UserMeta (e.g. made with createsuperuser) gets a JSON 404, not an HTML 500 page."""
        admin = User.objects.create_superuser(username='nometa', email='nometa@gmail.com', password='p@$$w0rd')
        client = APIClient()
        client.force_authenticate(user=admin)

        response = client.get('/api/auth/get_user_meta/')

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response['Content-Type'], 'application/json')


    def test_get_profile_public_quests(self):
        """Profile quests respect each quest's access level and the viewer's buddy status."""
        from journeys.models import SubmittedQuest, AccessibleBy

        creator = User.objects.create_user(username='creator', email='creator@gmail.com', password='p@$$w0rd')
        for name, access, approved in [("Public", AccessibleBy.EVERYONE, True),
                                       ("Unreviewed", AccessibleBy.EVERYONE, False),
                                       ("Friends", AccessibleBy.FRIENDS, False),
                                       ("Private", AccessibleBy.PRIVATE, True)]:
            SubmittedQuest.objects.create(name=name, description=name, user_name=creator.username,
                                          email=creator.email, created_by=creator, access=access,
                                          approved=approved)

        url = reverse(viewname="api-get-user-profile")

        # A non-buddy only sees quests shared with everyone that staff have approved
        response = self.client.post(url, {"username": "creator"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual({q["name"] for q in response.data["public_quests"]}, {"Public"})

        # A buddy also sees unreviewed and friends-only quests, but never private ones
        self.user.buddy.add(creator)
        response = self.client.post(url, {"username": "creator"}, format="json")
        self.assertEqual({q["name"] for q in response.data["public_quests"]},
                         {"Public", "Unreviewed", "Friends"})

        # The creator's email is not exposed to viewers
        for quest in response.data["public_quests"]:
            self.assertNotIn("email", quest)

        # Missing username is a bad request
        response = self.client.post(url, {}, format="json")
        self.assertEqual(response.status_code, 400)

        # Unknown username is not found
        response = self.client.post(url, {"username": "nobody"}, format="json")
        self.assertEqual(response.status_code, 404)

    def test_get_profile_quests_after_username_change(self):
        """Profile quests follow their creator after a username change, not the stale user_name on the quest."""
        from journeys.models import SubmittedQuest, AccessibleBy

        creator = User.objects.create_user(username='creator', email='creator@gmail.com', password='p@$$w0rd')
        SubmittedQuest.objects.create(name="Public", description="Public", user_name=creator.username,
                                      email=creator.email, created_by=creator, access=AccessibleBy.EVERYONE,
                                      approved=True)
        SubmittedQuest.objects.create(name="Friends", description="Friends", user_name=creator.username,
                                      email=creator.email, created_by=creator, access=AccessibleBy.FRIENDS)

        # The creator renames themself, and someone else claims the old username
        creator.username = 'renamed'
        creator.save()
        impostor = User.objects.create_user(username='creator', email='impostor@gmail.com', password='p@$$w0rd')
        self.user.buddy.add(impostor)

        url = reverse(viewname="api-get-user-profile")

        # The quests still show on the creator's profile under the new username
        response = self.client.post(url, {"username": "renamed"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual({q["name"] for q in response.data["public_quests"]}, {"Public"})

        # The account that took the old username doesn't get the creator's quests, even for a buddy of that account
        response = self.client.post(url, {"username": "creator"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["public_quests"], [])
        
    def test_registration_invalid_email(self):
        """Test signing up using invalid email."""

        invalid_emails = [
            'jackie<>ripper.gmail.com',
            'no-at-sign.com',
            'a@b',
            'two@@signs.com',
            'spaces in@gmail.com',
            '',
            None,
            123,
        ]
        for i, email in enumerate(invalid_emails):
            with self.subTest(email=email):
                username = f'invalidemail{i}'
                data = {
                    'firstname': 'hank',
                    'lastname': 'hank',
                    'username': username,
                    'email': email,
                    'password': 'p@$$w0rd',
                    'age': '23',
                    'sex': 'M'
                }
                request = self.factory.post(path='/register/', data=data, content_type='application/json')
                response = register(request)

                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.data['response'], 'Please enter a valid email address.')
                self.assertFalse(User.objects.filter(username=username).exists())

    def test_registration_missing_email(self):
        """Test signing up with no email field in the request."""

        data = {
            'firstname': 'hank',
            'lastname': 'hank',
            'username': 'missingemail',
            'password': 'p@$$w0rd',
            'age': '23',
            'sex': 'M'
        }
        request = self.factory.post(path='/register/', data=data, content_type='application/json')
        response = register(request)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['response'], 'Please enter a valid email address.')
        self.assertFalse(User.objects.filter(username='missingemail').exists())

    def test_request_email_change_invalid_email(self):
        """Test requesting an email change to an invalid email."""

        invalid_emails = [
            'jackie<>ripper.gmail.com',
            'no-at-sign.com',
            'a@b',
            'two@@signs.com',
            'spaces in@gmail.com',
            123,
        ]
        for email in invalid_emails:
            with self.subTest(email=email):
                response = self.client.post(reverse('request-email-change'), data={'new_email': email}, format='json')

                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.data['error'], 'Please enter a valid email address.')
                self.user_meta.refresh_from_db()
                self.assertIsNone(self.user_meta.pending_email)

    def test_request_email_change_missing_email(self):
        """Test requesting an email change with an empty, null or missing email."""

        for data in [{'new_email': ''}, {'new_email': '   '}, {'new_email': None}, {}]:
            with self.subTest(data=data):
                response = self.client.post(reverse('request-email-change'), data=data, format='json')

                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.data['error'], 'Please enter a new email address.')
                self.user_meta.refresh_from_db()
                self.assertIsNone(self.user_meta.pending_email)


class ResetPasswordRateLimitTestCase(TestCase):
    """Tests that the password reset endpoint can't be spammed."""

    def setUp(self) -> None:
        from django.core.cache import cache
        cache.clear()
        self.user = User.objects.create_user(
            username='resetuser',
            email='reset.user@gmail.com',
            password='p@$$w0rd'
        )
        self.url = reverse(viewname="api-reset_password")

    def post_reset(self, email, ip='10.0.0.1'):
        return self.client.post(self.url, data=json.dumps({'email': email}),
                                content_type='application/json', REMOTE_ADDR=ip)

    def test_repeat_request_for_same_email_is_blocked(self):
        from django.core import mail
        assert self.post_reset(self.user.email).status_code == 200
        response = self.post_reset(self.user.email)
        assert response.status_code == 429
        assert response.json()['response'] == 'RateLimited'
        assert len(mail.outbox) == 1

    def test_same_email_from_different_ip_is_still_blocked(self):
        assert self.post_reset(self.user.email, ip='10.0.0.1').status_code == 200
        assert self.post_reset(self.user.email, ip='10.0.0.2').status_code == 429

    def test_too_many_requests_from_one_ip_are_blocked(self):
        for i in range(5):
            assert self.post_reset(f'nobody{i}@gmail.com').status_code == 200
        assert self.post_reset(self.user.email).status_code == 429

    def test_other_ips_are_not_affected(self):
        for i in range(6):
            self.post_reset(f'nobody{i}@gmail.com', ip='10.0.0.1')
        assert self.post_reset(self.user.email, ip='10.0.0.2').status_code == 200

    def test_unknown_email_gets_same_response_as_registered_email(self):
        from django.core import mail
        registered = self.post_reset(self.user.email, ip='10.0.0.1')
        unknown = self.post_reset('nobody@gmail.com', ip='10.0.0.2')
        assert unknown.status_code == registered.status_code == 200
        assert unknown.json() == registered.json()
        assert len(mail.outbox) == 1

    def test_repeat_request_for_unknown_email_is_blocked(self):
        assert self.post_reset('nobody@gmail.com').status_code == 200
        assert self.post_reset('nobody@gmail.com').status_code == 429
