# -*- coding: utf-8 -*-
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework import serializers, status, viewsets
from rest_framework.response import Response

from api.permissions import BabyBuddyDjangoModelPermissions
from api.v2 import Pagination
from core.models import Child
from family.api import ScopedRelatedField
from trackers.access import (
    merge_hidden_children,
    visible_child_ids,
    visible_definitions,
    visible_entries,
)
from trackers import schema as tracker_schema
from trackers.models import TrackerDefinition, TrackerEntry


class DefinitionSerializer(serializers.ModelSerializer):
    children = ScopedRelatedField(
        queryset=Child.objects.all(), many=True, required=False
    )
    fields = serializers.JSONField(write_only=True, required=False)
    revision = serializers.SerializerMethodField()

    class Meta:
        model = TrackerDefinition
        fields = (
            "id",
            "slug",
            "name",
            "description",
            "category",
            "icon",
            "quick_log",
            "archived",
            "children",
            "fields",
            "revision",
        )
        read_only_fields = ("slug",)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get("request")
        if request is not None:
            # Never reveal children outside the requester's scope.
            data["children"] = visible_child_ids(request.user, instance)
        return data

    def get_revision(self, obj):
        current = obj.current
        if current is None:
            return None
        return {"number": current.number, "fields": current.fields}

    def validate(self, attrs):
        if self.instance is None and "fields" not in attrs:
            raise serializers.ValidationError({"fields": "This field is required."})
        if "fields" in attrs:
            previous = (
                [r.fields for r in self.instance.revisions.order_by("number")]
                if self.instance
                else []
            )
            try:
                tracker_schema.validate_schema(attrs["fields"], previous)
            except DjangoValidationError as error:
                raise serializers.ValidationError({"fields": error.messages})
        return attrs

    def save_with_revision(self, user):
        fields = self.validated_data.pop("fields", None)
        with transaction.atomic():
            if self.instance is None:
                definition = self.save(created_by=user)
            else:
                if "children" in self.validated_data:
                    self.validated_data["children"] = merge_hidden_children(
                        user, self.instance, self.validated_data["children"]
                    )
                definition = self.save()
            if fields is not None:
                definition.add_revision(fields, user=user)
        return definition


class DefinitionViewSet(viewsets.ModelViewSet):
    serializer_class = DefinitionSerializer
    permission_classes = [BabyBuddyDjangoModelPermissions]
    pagination_class = Pagination
    lookup_field = "slug"
    queryset = TrackerDefinition.objects.all()

    def get_queryset(self):
        return visible_definitions(self.request.user).prefetch_related("children")

    def perform_create(self, serializer):
        serializer.save_with_revision(self.request.user)

    def perform_update(self, serializer):
        serializer.save_with_revision(self.request.user)

    def destroy(self, request, *args, **kwargs):
        definition = self.get_object()
        if definition.entries.exists():
            return Response(
                {
                    "detail": "Archive a tracker with entries instead of deleting it.",
                    "code": "has_entries",
                },
                status=status.HTTP_409_CONFLICT,
            )
        return super().destroy(request, *args, **kwargs)


class EntrySerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(required=False)
    definition = serializers.SlugRelatedField(
        slug_field="slug", queryset=TrackerDefinition.objects.filter(archived=False)
    )

    def get_fields(self):
        fields = super().get_fields()
        request = self.context.get("request")
        if request is not None:
            fields["definition"].queryset = visible_definitions(
                request.user, TrackerDefinition.objects.filter(archived=False)
            )
        return fields

    child = ScopedRelatedField(queryset=Child.objects.all())
    revision = serializers.IntegerField(source="revision.number", read_only=True)

    class Meta:
        model = TrackerEntry
        fields = (
            "id",
            "definition",
            "revision",
            "child",
            "time",
            "values",
            "created",
            "updated",
        )
        read_only_fields = ("created", "updated")

    def validate(self, attrs):
        instance = self.instance
        definition = attrs.get("definition") or instance.definition
        if (
            instance is not None
            and "definition" in attrs
            and attrs["definition"] != instance.definition
        ):
            raise serializers.ValidationError(
                {"definition": "An entry cannot move to another tracker."}
            )
        revision = instance.revision if instance else definition.current
        if revision is None:
            raise serializers.ValidationError(
                {"definition": "This tracker has no fields yet."}
            )
        child = attrs.get("child") or instance.child
        if instance is None and not definition.available_for(child):
            raise serializers.ValidationError(
                {"child": "This tracker is not used for that child."}
            )
        if "values" in attrs:
            try:
                attrs["values"] = tracker_schema.validate_values(
                    revision.fields, attrs["values"]
                )
            except DjangoValidationError as error:
                raise serializers.ValidationError(
                    {
                        "values": (
                            error.message_dict
                            if hasattr(error, "error_dict")
                            else error.messages
                        )
                    }
                )
        elif instance is None:
            raise serializers.ValidationError({"values": "This field is required."})
        attrs["_revision"] = revision
        if "time" in attrs:
            from core.models import validate_time

            try:
                validate_time(attrs["time"], "time")
            except DjangoValidationError as error:
                raise serializers.ValidationError(error.message_dict)
        return attrs

    def create(self, validated_data):
        revision = validated_data.pop("_revision")
        return TrackerEntry.objects.create(revision=revision, **validated_data)

    def update(self, instance, validated_data):
        validated_data.pop("_revision", None)
        validated_data.pop("id", None)
        return super().update(instance, validated_data)


class EntryViewSet(viewsets.ModelViewSet):
    serializer_class = EntrySerializer
    permission_classes = [BabyBuddyDjangoModelPermissions]
    pagination_class = Pagination
    queryset = TrackerEntry.objects.all()

    def get_queryset(self):
        qs = visible_entries(
            self.request.user,
            TrackerEntry.objects.select_related("definition", "revision"),
        ).order_by("-time", "id")
        params = self.request.query_params
        if params.get("definition"):
            qs = qs.filter(definition__slug=params["definition"])
        if params.get("child"):
            qs = qs.filter(child_id=params["child"])
        if params.get("since"):
            qs = qs.filter(time__gte=params["since"])
        if params.get("until"):
            qs = qs.filter(time__lt=params["until"])
        return qs

    def create(self, request, *args, **kwargs):
        # A retried request with the same client-generated id returns the
        # entry it already created instead of making a duplicate.
        entry_id = request.data.get("id") if hasattr(request.data, "get") else None
        if entry_id:
            existing = self.get_queryset().filter(pk=entry_id).first()
            if existing is not None:
                return Response(
                    self.get_serializer(existing).data, status=status.HTTP_200_OK
                )
            if TrackerEntry.objects.filter(pk=entry_id).exists():
                return Response(
                    {"id": ["This id is already in use."], "code": "conflict"},
                    status=status.HTTP_409_CONFLICT,
                )
        return super().create(request, *args, **kwargs)

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)
