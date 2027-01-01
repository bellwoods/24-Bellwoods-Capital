"""Tests for the API docs: the OpenAPI schema at /api/schema/ and the Swagger UI and ReDoc
pages that render it (drf-spectacular, see HappinessAppApi/schema.py)."""

import yaml
from django.urls import reverse
from drf_spectacular.drainage import GENERATOR_STATS
from drf_spectacular.generators import SchemaGenerator
from drf_spectacular.validation import validate_schema

from HappinessAppApi.test_helpers import ApiTestCase, client_for


def operations(schema):
    for path, item in schema["paths"].items():
        for method, operation in item.items():
            if method in ("get", "post", "put", "patch", "delete"):
                yield path, method, operation


class ApiDocsTests(ApiTestCase):

    def get_schema(self):
        response = client_for().get(reverse("api-schema"))
        self.assertEqual(response.status_code, 200)
        return yaml.safe_load(response.content)

    def test_schema_is_public_valid_openapi(self):
        schema = self.get_schema()
        validate_schema(schema)  # raises if it isn't valid OpenAPI 3
        self.assertEqual(schema["info"]["title"], "Thrive API")
        self.assertIn("tokenAuth", schema["components"]["securitySchemes"])

    def test_docs_pages_load_without_logging_in(self):
        for name in ("api-docs", "api-redoc"):
            response = client_for().get(reverse(name))
            self.assertEqual(response.status_code, 200, name)
            self.assertIn("text/html", response["Content-Type"], name)
            # "@latest" from the CDN broke ReDoc once (blank page), so versions are pinned
            self.assertNotIn("@latest", response.content.decode(), name)

    def test_every_app_is_documented(self):
        paths = self.get_schema()["paths"]
        for prefix in ("/api/auth/", "/api/journeys/", "/api/progress/", "/api/questdata/",
                       "/api/messages/", "/api/survey/", "/api/surveydata/", "/api/achievements/",
                       "/api/chatbot/"):
            self.assertTrue(any(path.startswith(prefix) for path in paths), prefix)

    def test_function_views_get_a_json_body(self):
        # Most endpoints are @api_view functions without a serializer; they are documented
        # as taking and returning a JSON object rather than having no body at all
        login = self.get_schema()["paths"]["/api/auth/login/"]["post"]
        self.assertIn("application/json", login["requestBody"]["content"])
        self.assertIn("application/json", login["responses"]["200"]["content"])

    def test_docstrings_become_descriptions(self):
        operation = self.get_schema()["paths"]["/api/auth/match-phone-numbers/"]["post"]
        self.assertIn("phone numbers belong to Thrive users", operation["description"])

    def test_public_and_protected_endpoints_are_marked(self):
        schema = self.get_schema()
        login = schema["paths"]["/api/auth/login/"]["post"]
        self.assertIn({}, login["security"])  # usable without a token
        user_meta = schema["paths"]["/api/auth/get_user_meta/"]["get"]
        self.assertEqual(user_meta["security"], [{"tokenAuth": []}])

    def test_tag_fields_are_lists_of_strings(self):
        tags = self.get_schema()["components"]["schemas"]["LockedQuest"]["properties"]["tags"]
        self.assertEqual(tags, {"type": "array", "items": {"type": "string"}})

    def test_schema_generates_without_errors(self):
        # A view or serializer drf-spectacular can't read would leave a gap in the docs
        GENERATOR_STATS.reset()
        SchemaGenerator().get_schema(request=None, public=True)
        self.assertEqual(dict(GENERATOR_STATS._error_cache), {})
