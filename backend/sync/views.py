from django.db import connection
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, BasePermission
from rest_framework.response import Response

from core.models import RestaurantMembership

from .models import SyncOperation
from .monitoring import full_status
from .worker import retry_operations


class IsServerAdmin(BasePermission):
    """Superusers, or active OWNER/MANAGER members of any restaurant."""

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if user.is_superuser:
            return True
        return RestaurantMembership.objects.filter(
            user=user,
            is_active=True,
            role__in=[RestaurantMembership.Role.OWNER, RestaurantMembership.Role.MANAGER],
        ).exists()


@api_view(["GET"])
@permission_classes([AllowAny])
def liveness(request):
    """Cheap container health check: process up + database reachable."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        return Response({"status": "ok"})
    except Exception:
        return Response({"status": "database_unavailable"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)


@api_view(["GET"])
@permission_classes([IsServerAdmin])
def system_status(request):
    return Response(full_status())


def _op_json(op):
    return {
        "operation_id": str(op.operation_id),
        "event_id": str(op.event_id),
        "event_type": op.event_type,
        "entity_type": op.entity_type,
        "entity_id": op.entity_id,
        "entity_version": op.entity_version,
        "status": op.status,
        "retry_count": op.retry_count,
        "created_at": op.created_at,
        "last_attempt_at": op.last_attempt_at,
        "next_attempt_at": op.next_attempt_at,
        "acknowledged_at": op.acknowledged_at,
        "last_error": op.last_error,
    }


@api_view(["GET"])
@permission_classes([IsServerAdmin])
def operation_list(request):
    qs = SyncOperation.objects.order_by("-id")
    wanted = request.query_params.get("status")
    if wanted:
        if wanted not in SyncOperation.Status.values:
            return Response({"detail": "Invalid status."}, status=status.HTTP_400_BAD_REQUEST)
        qs = qs.filter(status=wanted)
    try:
        limit = max(1, min(int(request.query_params.get("limit", 50)), 200))
    except ValueError:
        limit = 50
    return Response([_op_json(op) for op in qs[:limit]])


@api_view(["POST"])
@permission_classes([IsServerAdmin])
def operation_retry(request):
    ids = request.data.get("operation_ids")
    qs = SyncOperation.objects.all()
    if ids is not None:
        if not isinstance(ids, list) or len(ids) > 1000:
            return Response({"detail": "operation_ids must be a list."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            qs = qs.filter(operation_id__in=ids)
        except Exception:
            return Response({"detail": "Invalid operation id."}, status=status.HTTP_400_BAD_REQUEST)
    return Response({"requeued": retry_operations(qs)})
