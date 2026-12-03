from django.apps import AppConfig
from django.contrib.auth import get_user_model
from django.db.models.signals import post_save


class TicketsConfig(AppConfig):
    name = 'tickets'
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        from .models import UserProfile

        post_save.connect(
            self.create_user_profile,
            sender=get_user_model(),
            dispatch_uid="tickets.create_user_profile",
        )

    @staticmethod
    def create_user_profile(sender, instance, created, **kwargs):
        if created:
            from .models import UserProfile

            role = UserProfile.Role.ADMIN if instance.is_superuser else UserProfile.Role.CUSTOMER
            UserProfile.objects.get_or_create(user=instance, defaults={"role": role})
