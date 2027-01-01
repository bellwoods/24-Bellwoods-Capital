"""OpenAPI schema generation for the API docs (/api/docs/, /api/redoc/, /api/schema/).

drf-spectacular builds the schema from the URL routes and each view's serializer. Most
endpoints here are function views (@api_view) that read request.data directly and return
plain dicts, so there's no serializer to describe their bodies. By default drf-spectacular
logs an error for each of them and documents no body at all.

ThriveAutoSchema keeps the detailed schemas for views that do have a serializer, and
documents the others as taking and returning a JSON object. Their docstrings still become
the endpoint descriptions. To document an endpoint's exact fields, add a serializer, or
decorate the view with drf_spectacular.utils.extend_schema(request=..., responses=...).
"""
from drf_spectacular.extensions import OpenApiSerializerFieldExtension
from drf_spectacular.openapi import AutoSchema
from drf_spectacular.plumbing import build_array_type, build_basic_type
from drf_spectacular.types import OpenApiTypes
from rest_framework.generics import GenericAPIView

# Methods whose request can have a body
BODY_METHODS = {"POST", "PUT", "PATCH"}


class ThriveAutoSchema(AutoSchema):

    def _has_serializer(self):
        view = self.view
        if isinstance(view, GenericAPIView):
            try:
                return view.get_serializer_class() is not None
            except Exception:
                # GenericAPIView raises when it has no serializer_class
                return False
        return (
            callable(getattr(view, "get_serializer", None))
            or callable(getattr(view, "get_serializer_class", None))
            or hasattr(view, "serializer_class")
        )

    def get_request_serializer(self):
        if self._has_serializer():
            return super().get_request_serializer()
        return OpenApiTypes.OBJECT if self.method in BODY_METHODS else None

    def get_response_serializers(self):
        if self._has_serializer():
            return super().get_response_serializers()
        return OpenApiTypes.OBJECT

    def get_auth(self):
        # Views with @permission_classes([]) (login, register, ...) work without a token.
        # drf-spectacular only marks AllowAny views as public, so add the "no auth" option
        # here too, or the docs would say these need a token.
        auth = super().get_auth()
        if not self.view.get_permissions() and {} not in auth:
            auth.append({})
        return auth


class TagListFieldExtension(OpenApiSerializerFieldExtension):
    """django-taggit's tag field is a list of tag names (e.g. ["walk", "outdoors"]); without
    this, drf-spectacular can't tell and documents it as a single string."""
    target_class = "taggit.serializers.TagListSerializerField"

    def map_serializer_field(self, auto_schema, direction):
        return build_array_type(build_basic_type(OpenApiTypes.STR))
