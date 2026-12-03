# -*- coding: utf-8 -*-
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from events import sync


class SyncThrottle(UserRateThrottle):
    rate = "120/min"


class SyncPush(APIView):
    """Replay operations recorded on a device while it was offline."""

    permission_classes = [permissions.IsAuthenticated]
    throttle_classes = [SyncThrottle]

    def post(self, request):
        if not isinstance(request.data, dict):
            return Response(
                {"detail": "Expected an object.", "code": "invalid"}, status=400
            )
        try:
            result = sync.push(request, request.data)
        except ValueError as error:
            return Response({"detail": str(error), "code": "invalid"}, status=400)
        return Response(result, status=status.HTTP_200_OK)


class SyncPull(APIView):
    """Changes after a cursor, including deletions, for records the user may see."""

    permission_classes = [permissions.IsAuthenticated]
    throttle_classes = [SyncThrottle]

    def get(self, request):
        return Response(
            sync.pull(request.user, request.query_params.get("cursor", "0"))
        )
