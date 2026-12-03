from django.conf import settings
from django.db import migrations


def create_memberships(apps, schema_editor):
    User = apps.get_model(*settings.AUTH_USER_MODEL.split("."))
    Membership = apps.get_model("family", "Membership")
    read_only = settings.BABY_BUDDY["READ_ONLY_GROUP_NAME"]
    caregiver = settings.BABY_BUDDY["CAREGIVER_GROUP_NAME"]
    existing = set(Membership.objects.values_list("user_id", flat=True))
    for user in User.objects.all():
        if user.pk in existing:
            continue
        names = set(user.groups.values_list("name", flat=True))
        if user.is_superuser or user.is_staff:
            role = "owner"
        elif read_only in names and caregiver not in names:
            role = "viewer"
        else:
            role = "caregiver"
        # Existing users keep access to every child, as in Baby Buddy.
        Membership.objects.create(user=user, role=role, all_children=True)


class Migration(migrations.Migration):
    dependencies = [
        ("family", "0001_initial"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [migrations.RunPython(create_memberships, migrations.RunPython.noop)]
