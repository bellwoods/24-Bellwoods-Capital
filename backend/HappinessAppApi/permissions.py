"""Permission classes shared by the apps."""

from rest_framework.permissions import SAFE_METHODS, BasePermission


class IsStaffOrReadOnly(BasePermission):
    """Anyone can read; only staff can create, edit or delete.

    Used for the app's built-in content (journeys, quests, surveys), which every user
    sees but only the team manages.
    """

    def has_permission(self, request, view):
        return request.method in SAFE_METHODS or bool(request.user and request.user.is_staff)
