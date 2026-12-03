from rest_framework import status
from rest_framework.response import Response

from .models import RestaurantMembership


def server_only_denial(detail="This operation is only available on the main server (A1)."):
    from sync import conf

    if conf.is_client_device():
        return Response({"detail": detail}, status=status.HTTP_403_FORBIDDEN)
    return None


def has_restaurant_role(user, restaurant_id, roles=None):
    if user.is_superuser:
        return True

    memberships = RestaurantMembership.objects.filter(
        user=user,
        restaurant_id=restaurant_id,
        is_active=True,
    )
    if roles is not None:
        memberships = memberships.filter(role__in=roles)
    return memberships.exists()


def accessible_restaurant_ids(user, roles=None):
    if user.is_superuser:
        return None

    memberships = RestaurantMembership.objects.filter(
        user=user,
        is_active=True,
    )
    if roles is not None:
        memberships = memberships.filter(role__in=roles)
    return memberships.values_list("restaurant_id", flat=True)
