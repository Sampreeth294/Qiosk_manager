"""Assign a local user's RestaurantMembership for a synced restaurant on A2."""
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.ids import is_object_id, to_object_id
from core.models import Restaurant, RestaurantMembership


class Command(BaseCommand):
    help = "Assign or update a local user's RestaurantMembership for a restaurant."

    def add_arguments(self, parser):
        parser.add_argument("--username", required=True)
        parser.add_argument(
            "--role",
            default=RestaurantMembership.Role.STAFF,
            choices=RestaurantMembership.Role.values,
        )
        parser.add_argument(
            "--restaurant-id",
            default=None,
            help="Restaurant ObjectId (optional if exactly one active restaurant exists).",
        )

    @transaction.atomic
    def handle(self, *args, **opts):
        User = get_user_model()
        user = User.objects.filter(username=opts["username"]).first()
        if user is None:
            raise CommandError(f"User {opts['username']!r} does not exist.")

        if opts["restaurant_id"]:
            raw_id = opts["restaurant_id"]
            if not is_object_id(raw_id):
                raise CommandError(f"Invalid restaurant ObjectId: {raw_id!r}")
            restaurant = Restaurant.objects.filter(pk=to_object_id(raw_id)).first()
            if restaurant is None:
                raise CommandError(f"Restaurant {raw_id!r} not found.")
        else:
            restaurants = list(Restaurant.objects.filter(is_active=True)[:2])
            if not restaurants:
                raise CommandError(
                    "No restaurants exist locally yet. Wait for sync from A1 before assigning memberships."
                )
            if len(restaurants) > 1:
                raise CommandError("Multiple restaurants exist; specify --restaurant-id.")
            restaurant = restaurants[0]

        membership, created = RestaurantMembership.objects.update_or_create(
            user=user,
            restaurant=restaurant,
            defaults={"role": opts["role"], "is_active": True},
        )
        verb = "Created" if created else "Updated"
        self.stdout.write(
            self.style.SUCCESS(
                f"{verb} membership: {user.username} -> {restaurant.name} ({membership.role})"
            )
        )
