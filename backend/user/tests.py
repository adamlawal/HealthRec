from datetime import timedelta
from unittest.mock import Mock, patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from .models import DailyHealthData, UserCredentials
from .utils import refresh_access_token


def google_replies(email_verified):
    token = Mock(ok=True, json=lambda: {'access_token': 'token'})
    info = Mock(ok=True, json=lambda: {'email': 'ada@example.com', 'email_verified': email_verified})
    return patch('user.views.requests.post', return_value=token), patch('user.views.requests.get', return_value=info)


class AuthTests(APITestCase):
    def setUp(self):
        cache.clear()

    def test_signup_rejects_weak_password(self):
        r = self.client.post(reverse('basic_signup'), {'username': 'ada@example.com', 'password': '12345'})
        self.assertEqual(r.status_code, 400)
        self.assertFalse(User.objects.exists())

    def test_signup_then_login(self):
        body = {'username': 'ada@example.com', 'password': 'long-enough-phrase-42'}
        self.assertEqual(self.client.post(reverse('basic_signup'), body).status_code, 200)
        self.assertIn('token', self.client.post(reverse('login'), body).json())

    def test_login_is_throttled(self):
        body = {'username': 'ada@example.com', 'password': 'wrong'}
        codes = [self.client.post(reverse('login'), body).status_code for _ in range(11)]
        self.assertEqual(codes[:10], [401] * 10)
        self.assertEqual(codes[10], 429)

    def test_signup_error_hides_exception_text(self):
        with patch('user.views.User.objects.create_user', side_effect=RuntimeError('db password is hunter2')):
            r = self.client.post(reverse('basic_signup'), {'username': 'a@example.com', 'password': 'long-enough-phrase-42'})
        self.assertEqual(r.status_code, 500)
        self.assertNotIn('hunter2', r.content.decode())

    @override_settings(GOOGLE_CLIENT_ID='client-id', GOOGLE_CLIENT_SECRET='secret')
    def test_google_login_builds_url_without_a_secret_file(self):
        r = self.client.get(reverse('google_login'))
        self.assertEqual(r.status_code, 200)
        self.assertIn('client_id=client-id', r.json()['authUrl'])

    def test_google_callback_requires_verified_email(self):
        post, get = google_replies(False)
        with post, get:
            r = self.client.post(reverse('google_callback'), {'code': 'x'})
        self.assertEqual(r.status_code, 400)
        self.assertFalse(User.objects.exists())

    def test_google_callback_creates_user_without_password(self):
        post, get = google_replies(True)
        with post, get:
            r = self.client.post(reverse('google_callback'), {'code': 'x'})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(User.objects.get().has_usable_password())


class HealthDataTests(APITestCase):
    def test_requires_login(self):
        self.assertEqual(self.client.get(reverse('health_data')).status_code, 401)

    def test_user_sees_only_their_own_data(self):
        ada = User.objects.create_user('ada')
        bob = User.objects.create_user('bob')
        DailyHealthData.objects.create(user=bob, date=timezone.now().date(), steps=987654)
        self.client.force_authenticate(ada)
        for name in ('health_data', 'step_data', 'download_health_data'):
            self.assertNotIn('987654', self.client.get(reverse(name)).content.decode(), name)


class TokenRefreshTests(APITestCase):
    def test_expired_token_is_refreshed_and_saved(self):
        user = User.objects.create_user('ada')
        UserCredentials.objects.create(
            user=user, access_token='old', refresh_token='r', expires_at=timezone.now() - timedelta(hours=1))

        def refresh(creds, _request):
            creds.token = 'new'
            creds.expiry = (timezone.now() + timedelta(hours=1)).replace(tzinfo=None)

        with patch('user.utils.Credentials.refresh', autospec=True, side_effect=refresh):
            refresh_access_token(user)
        self.assertEqual(UserCredentials.objects.get(user=user).access_token, 'new')

    def test_no_credentials(self):
        self.assertIsNone(refresh_access_token(User.objects.create_user('ada')))
