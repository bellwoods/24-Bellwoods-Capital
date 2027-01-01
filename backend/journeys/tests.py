from django.test import TestCase, RequestFactory
from .views import *
from .models import *
from rest_framework.test import APIClient, force_authenticate
from django.urls import reverse

# Create your tests here.
class JourneyAndQuestTest(TestCase):
    """This is a test class for functions of the Journeys model and the Quests model.

    Additonally, the tutorial I am following to create the tests is this:
    https://docs.djangoproject.com/en/4.1/topics/testing/advanced/#django.test.RequestFactory
    """
    client: APIClient
    factory: RequestFactory
    quest_1: Quest
    quest_2: Quest
    journey: Journey

    def setUp(self) -> None:
        self.client = APIClient()  # This is a client object, used to create and send requests.
        self.factory = RequestFactory()     # Used to send requests without dealing with headers and routing.

        # Only staff can create, edit or delete built-in journeys and quests
        staff = User.objects.create_user(username="admin", email="admin@test.com", password="password",
                                         is_staff=True)
        self.client.force_authenticate(user=staff)

        # Create test quest 1
        self.quest_1 = Quest.objects.create(name="Test Quest 1", description="Test Quest 1 Description")
        self.quest_1.save()

        # Create test quest 2
        self.quest_2 = Quest.objects.create(name="Test Quest 1", description="Test Quest 1 Description")
        self.quest_2.save()

        # Create a test journey with the two quests
        self.journey = Journey.objects.create(name="Test Journey", description="Test Journey Description")
        self.journey.save()

        # Add quest 1 to journey
        journeyQuests = JourneyQuests.objects.create(journey_id=self.journey.pk, quest_id=self.quest_1.pk, order=1)
        journeyQuests.save()

        # Add quest 2 to journey
        journeyQuests = JourneyQuests.objects.create(journey_id=self.journey.pk, quest_id=self.quest_2.pk, order=2)
        journeyQuests.save()

    # Test instructions field of quest model
    def test_instruction_default(self) -> None:
        """Tests the instructions field's default value is 'placeholder'."""
        self.assertEquals(self.quest_1.instructions, "placeholder")

    # Test quests get method
    def test_get_quest(self) -> None:
        """This function tests whether we can return a specific quest.

        In this case, we test if we can successfully return Test Quest 1.
        """
        # This is adding the arguments necessary to test the view.
        # I followed this tutorial:
        # https://stackoverflow.com/questions/58387545/django-reverse-dynamic-urls-with-multiple-arguments-using-django-views
        url = reverse(viewname="api-quest", kwargs={'qid':self.quest_1.pk})

        response = self.client.get(path=url)

        # Test the request went through properly
        self.assertEquals(response.status_code, 200)

    # Test quests post method
    def test_create_quest(self) -> None:
        """Tests whether we can create a new quest to a journey."""
        url = reverse(viewname="api-quests", kwargs={'jid': self.journey.pk})

        response = self.client.post(path=url, data={'name': "Test Quest 3", "description": "Test Quest 3 Description"})

        # Test the request went through properly
        self.assertEquals(response.status_code, 200)

        self.test_update_quest()

    # Test quests put method
    def test_update_quest(self) -> None:
        """Tests whether we can update quest information. """
        url = reverse(viewname="api-quest", kwargs={'qid':self.quest_1.pk})

        response = self.client.put(path=url, data={'name': 'Updated Quest 1', "description": "New Stuff"})

        # Test the request went through properly
        self.assertEquals(response.status_code, 200)

        self.test_delete_quest()

    # Test quests delete method
    def test_delete_quest(self) -> None:
        """Tests whether we can delete a quest."""
        url = reverse(viewname="api-quest", kwargs={'qid':self.quest_1.pk})

        response = self.client.delete(path=url)

        # Test the request went through properly
        self.assertEquals(response.status_code, 200)

    # Test featured quests get method
    def test_get_all_quests(self) -> None:
        """This function test whether we can return the whole list of quests.
        """
        url = reverse(viewname="api-get-featured-quests")

        # Create test tag for user
        self.tag = Tag.objects.create(name="Test Tag")
        self.user_tag_score = UserTagScore.objects.create(
            tag=self.tag,
            score=10.0,
            count=1
        )

        # Create user and force authenticate
        self.user = User.objects.create_user(username="user", password="password")
        self.user.tag_scores.add(self.user_tag_score)

        request = RequestFactory().get(path=url)
        self.client.force_authenticate(user=self.user)

        response = self.client.get(path=url)

        # Test the request went through properly
        self.assertEquals(response.status_code, 200)
        self.assertEqual(len(response.data), 2)

    # Test journey get method
    def test_get_journey(self) -> None:
        """Tests whether we can get a specific journey.

        In this case, test if we can successfully return Test Journey.
        """
        url = reverse(viewname="api-journey", kwargs={'jid':self.journey.pk})

        response = self.client.get(path=url)

        # Test the request went through properly
        self.assertEquals(response.status_code, 200)

    # Test journey put method
    def test_update_journey(self) -> None:
        """Tests whether we can update journey information."""
        url = reverse(viewname="api-journey", kwargs={'jid':self.journey.pk})

        response = self.client.put(path=url, data={'name': 'Updated Journey', "description": 'Updated Description'})

        # Test the request went through properly
        self.assertEquals(response.status_code, 200)

        self.test_delete_journey()

    # Test journey delete method
    def test_delete_journey(self) -> None:
        """Tests whether we can delete a journey."""
        url = reverse(viewname="api-journey", kwargs={'jid':self.journey.pk})

        response = self.client.delete(path=url)

        # Test the request went through properly
        self.assertEquals(response.status_code, 200)

    # Test journeys get method
    def test_get_journeys(self) -> None:
        """Tests whether we can get all journeys."""
        url = reverse(viewname="api-journeys")

        self.tag = Tag.objects.create(name="Test Tag")
        self.user_tag_score = UserTagScore.objects.create(
            tag=self.tag,
            score=10.0,
            count=1
        )

        self.user = User.objects.create_user(username="user", password="password")
        self.user.tag_scores.add(self.user_tag_score)

        request = RequestFactory().get(path=url)
        self.client.force_authenticate(user=self.user)

        response = self.client.get(path=url)

        # Test the request went through properly
        self.assertEquals(response.status_code, 200)



class SubmittedJourneyTest(TestCase):
    """This is a test class for functions of the Journeys model and the Quests model.

    Additonally, the tutorial I am following to create the tests is this:
    https://docs.djangoproject.com/en/4.1/topics/testing/advanced/#django.test.RequestFactory
    """
    user: User
    client: APIClient
    factory: RequestFactory
    quest_1: Quest
    quest_2: Quest
    journey: SubmittedJourney

    def setUp(self) -> None:
        self.client = APIClient()  # This is a client object, used to create and send requests.
        self.factory = RequestFactory()     # Used to send requests without dealing with headers and routing.

        self.user = User.objects.create_user(
            username="username",
            email="test@test.com",
            password="password"
        )

        # Create test quest 1
        self.quest_1 = Quest.objects.create(name="Test Quest 1", description="Test Quest 1 Description")
        self.quest_1.save()

        # Create test quest 2
        self.quest_2 = Quest.objects.create(name="Test Quest 2", description="Test Quest 2 Description")
        self.quest_2.save()

        # Create a test journey with the two quests
        self.journey = SubmittedJourney.objects.create(name="Test Journey", description="Test Journey Description")
        self.journey.save()

        # Add quest 1 to journey
        journeyQuests = SubmittedJourneyQuests.objects.create(journey_id=self.journey.pk, quest_id=self.quest_1.pk, order=1)
        journeyQuests.save()

        # Add quest 2 to journey
        journeyQuests = SubmittedJourneyQuests.objects.create(journey_id=self.journey.pk, quest_id=self.quest_2.pk, order=2)
        journeyQuests.save()

        def test_creating_journey():

            url = reverse(viewname="api-submit-journeys", kwargs={})
            form_data = {
                'name': 'CreatedJourney',
                'description': 'a journey being tested',
                'quests': [self.quest_1, self.quest_2],
                'email': self.user.email,
                'user_name': self.user.get_username(),
                'accessibleBy': AccessibleBy.PRIVATE,
            }
            self.client.post(path=url, data=form_data)

            sub_journey = SubmittedJourney.objets.filter(name='CreatedJourney', description='a journey being tested').first()
            self.assertNotEquals(sub_journey, None)

    def test_created_quests_and_journeys_reject_duplicate_names(self) -> None:
        self.client.force_authenticate(user=self.user)

        quest_url = reverse(viewname="api-new-quest")
        quest_data = {
            'name': 'Unique User Quest',
            'description': 'A user-created quest',
            'user_name': self.user.get_username(),
            'email': self.user.email,
            'accessibleBy': AccessibleBy.PRIVATE,
        }
        created_quest_response = self.client.post(path=quest_url, data=quest_data)
        self.assertEqual(created_quest_response.status_code, 201)
        duplicate_quest_response = self.client.post(path=quest_url, data=quest_data)
        self.assertEqual(duplicate_quest_response.status_code, 400)
        self.assertEqual(
            duplicate_quest_response.json()['name'][0],
            "A quest with this name already exists in your Created Library."
        )
        quest_target_data = {**quest_data, 'name': 'Quest Rename Target'}
        quest_target_response = self.client.post(path=quest_url, data=quest_target_data)
        self.assertEqual(quest_target_response.status_code, 201)
        quest_update_url = reverse(
            viewname="api-update-user-quest",
            kwargs={'qid': created_quest_response.json()['id']}
        )
        duplicate_quest_update = self.client.patch(
            path=quest_update_url,
            data={'name': 'Quest Rename Target'}
        )
        self.assertEqual(duplicate_quest_update.status_code, 400)
        self.assertEqual(
            duplicate_quest_update.json()['name'][0],
            "A quest with this name already exists in your Created Library."
        )
        self.assertEqual(
            SubmittedQuest.objects.get(pk=created_quest_response.json()['id']).name,
            'Unique User Quest'
        )

        journey_url = reverse(viewname="api-submit-journeys")
        journey_data = {
            'name': 'Unique User Journey',
            'description': 'A user-created journey',
            'submitted_quests': f'{self.quest_1.name},{self.quest_2.name}',
            'user_name': self.user.get_username(),
            'email': self.user.email,
            'accessibleBy': AccessibleBy.PRIVATE,
        }
        created_journey_response = self.client.post(path=journey_url, data=journey_data)
        self.assertEqual(created_journey_response.status_code, 201)
        duplicate_journey_response = self.client.post(path=journey_url, data=journey_data)
        self.assertEqual(duplicate_journey_response.status_code, 400)
        self.assertEqual(
            duplicate_journey_response.json()['name'][0],
            "A journey with this name already exists in your Created Library."
        )
        journey_target_data = {**journey_data, 'name': 'Journey Rename Target'}
        journey_target_response = self.client.post(path=journey_url, data=journey_target_data)
        self.assertEqual(journey_target_response.status_code, 201)
        journey_update_url = reverse(
            viewname="api-update-user-journey",
            kwargs={'jid': created_journey_response.json()['id']}
        )
        duplicate_journey_update = self.client.patch(
            path=journey_update_url,
            data={'name': 'Journey Rename Target'}
        )
        self.assertEqual(duplicate_journey_update.status_code, 400)
        self.assertEqual(
            duplicate_journey_update.json()['name'][0],
            "A journey with this name already exists in your Created Library."
        )
        self.assertEqual(
            SubmittedJourney.objects.get(pk=created_journey_response.json()['id']).name,
            'Unique User Journey'
        )


    # Test journeys post method
    def test_create_journey(self) -> None:
        """Tests whether we can create a new journey."""
        url = reverse(viewname="api-journeys")

        # Only staff can create built-in journeys
        self.user.is_staff = True
        self.user.save()
        self.client.force_authenticate(user=self.user)
        response = self.client.post(path=url, data={"name": "Test Journey 2", "description": "Test Journey 2 Description"})

        # Test the request went through properly
        self.assertEquals(response.status_code, 200)

    def submit_journey(self, access):
        """Submits a user journey with both test quests through the endpoint the app uses."""
        self.client.force_authenticate(user=self.user)
        url = reverse(viewname="api-submit-journeys")
        return self.client.post(path=url, data={
            'name': 'Shared Journey',
            'description': 'a journey being tested',
            'submitted_quests': 'Test Quest 1,Test Quest 2',
            'email': self.user.email,
            'user_name': self.user.get_username(),
            'accessibleBy': access,
            'isUserJourney': 'true',
        }, format='multipart')

    def test_submit_journey_for_everyone(self) -> None:
        """Submitting a journey for everyone saves exactly one journey and notifies the admin."""
        from django.core import mail

        response = self.submit_journey(AccessibleBy.EVERYONE)

        self.assertEqual(response.status_code, 201)
        journeys = SubmittedJourney.objects.filter(name='Shared Journey')
        self.assertEqual(journeys.count(), 1)
        self.assertEqual(journeys.first().access, AccessibleBy.EVERYONE)
        self.assertEqual(journeys.first().quests.count(), 2)
        self.assertEqual(len(mail.outbox), 1)

    def test_submit_journey_when_admin_email_fails(self) -> None:
        """A failed admin email doesn't fail the submission or leave extra copies."""
        from unittest.mock import patch

        with patch('journeys.views.send_mail', side_effect=Exception("SMTP down")):
            response = self.submit_journey(AccessibleBy.EVERYONE)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(SubmittedJourney.objects.filter(name='Shared Journey').count(), 1)

class HistoricalJourneyAndQuestTest(TestCase):
    client: APIClient
    quest_1:Quest
    quest_2:Quest
    journey:Journey

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username="user", password="password")
        UserMeta.objects.create(user=self.user, firstname="first", lastname="last", age=20, sex="F")
        self.client.force_authenticate(user=self.user)

        # Completing a quest without a difficulty crashes (#38), so both quests have one
        self.quest_1 = Quest.objects.create(name="Quest 1", description="blahblah", difficulty=1)
        self.quest_1.save()
        self.quest_2 = Quest.objects.create(name="Quest 2", description="yadayada", difficulty=1)
        self.quest_2.save()

        self.journey = Journey.objects.create(name=" THE Journey", description = "Humble beginnings")
        self.journey.save()

        # Add quest 1 to journey
        journeyQuests = JourneyQuests.objects.create(journey_id=self.journey.pk, quest_id=self.quest_1.pk, order=1)
        journeyQuests.save()

        # Add quest 2 to journey
        journeyQuests = JourneyQuests.objects.create(journey_id=self.journey.pk, quest_id=self.quest_2.pk, order=2)
        journeyQuests.save()

    def test_completion(self):
        """ Test completing a quest and filtering it out."""

        # === Test completing a quest & historical field updating ===
        feedback = {"answer": "answer", "feeling_rating": 5, "quest_rating": 5, "survey_answer": "survey"}
        qid = self.quest_1.pk
        url = reverse(viewname='api-progress-completeQuest', kwargs={'qid': qid})
        response = self.client.post(path=url, data=feedback, format='json')

        self.assertEquals(response.data["Success"], "Success")

        modtype = ContentType.objects.get_for_model(self.quest_1)
        hquest1 = HistoricalQuest.objects.get(quest_id=qid, content_type=modtype)
        # If the get fails then this means there was an issue with creating the
        # HistoricalQuest.
        self.assertEquals(hquest1.completed, True)
        self.assertEquals(hquest1.quest.name, "Quest 1")

        # The journey has no history until all of its quests are completed
        modtype = ContentType.objects.get_for_model(self.journey)
        self.assertFalse(HistoricalJourney.objects.filter(journey_id=self.journey.pk, content_type=modtype).exists())

        # === Test completion of Journey ===
        qid = self.quest_2.pk
        url = reverse(viewname='api-progress-completeQuest', kwargs={'qid': qid})
        response = self.client.post(path=url, data=feedback, format='json')
        self.assertEquals(response.data["Success"], "Success")

        modtype = ContentType.objects.get_for_model(self.journey)
        hjourney = HistoricalJourney.objects.get(journey_id=self.journey.pk, content_type=modtype)
        self.assertEquals(hjourney.completed, True)

