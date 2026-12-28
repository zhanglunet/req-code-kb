"""What Django REST framework does by itself, written as a small Python
package of the same names.

``class Posts(ModelViewSet)`` with a queryset and a serializer answers six
endpoints without a function in the project. Read together with the project,
these classes lead from ``list`` to its ``get_queryset``, and from ``create``
to the ``perform_create``, the serializer and the model it has. Only what can
lead back into a project is written down. Nothing here is shown: a step in
these files becomes part of what called it (``chain._folded``).

An annotation here names the method of the same class that gives such a value.
It also holds for the parameters of methods that a project puts in the place
of these.
"""

from __future__ import annotations

REST_FRAMEWORK = {
    "rest_framework/__init__.py": "",
    "rest_framework/views.py": """
class APIView:
    def initial(self, request):
        self.perform_authentication(request)
        self.check_permissions(request)
        self.check_throttles(request)

    def perform_authentication(self, request):
        pass

    def check_permissions(self, request):
        self.get_permissions()

    def check_object_permissions(self, request, obj):
        self.get_permissions()

    def get_permissions(self):
        return self.permission_classes

    def check_throttles(self, request):
        self.get_throttles()

    def get_throttles(self):
        return self.throttle_classes
""",
    "rest_framework/generics.py": """
from rest_framework import mixins, views

class GenericAPIView(views.APIView):
    queryset = None
    serializer_class = None

    def get_queryset(self):
        return self.queryset.all()

    def get_object(self):
        queryset = self.get_queryset()
        self.filter_queryset(queryset)
        self.check_object_permissions(self.request, None)
        return queryset.get()

    def filter_queryset(self, queryset: get_queryset):
        return queryset

    def paginate_queryset(self, queryset: get_queryset):
        return queryset.count()

    def get_paginated_response(self, data):
        return None

    def get_serializer(self, *args, **kwargs):
        self.get_serializer_context()
        return self.get_serializer_class()()

    def get_serializer_class(self):
        return self.serializer_class

    def get_serializer_context(self):
        return {}

class CreateAPIView(mixins.CreateModelMixin, GenericAPIView):
    def post(self, request):
        return self.create(request)

class ListAPIView(mixins.ListModelMixin, GenericAPIView):
    def get(self, request):
        return self.list(request)

class RetrieveAPIView(mixins.RetrieveModelMixin, GenericAPIView):
    def get(self, request):
        return self.retrieve(request)

class DestroyAPIView(mixins.DestroyModelMixin, GenericAPIView):
    def delete(self, request):
        return self.destroy(request)

class UpdateAPIView(mixins.UpdateModelMixin, GenericAPIView):
    def put(self, request):
        return self.update(request)
    def patch(self, request):
        return self.partial_update(request)

class ListCreateAPIView(ListAPIView, CreateAPIView):
    pass

class RetrieveUpdateAPIView(RetrieveAPIView, UpdateAPIView):
    pass

class RetrieveDestroyAPIView(RetrieveAPIView, DestroyAPIView):
    pass

class RetrieveUpdateDestroyAPIView(RetrieveAPIView, UpdateAPIView, DestroyAPIView):
    pass
""",
    "rest_framework/mixins.py": """
class CreateModelMixin:
    def create(self, request):
        serializer = self.get_serializer()
        serializer.is_valid()
        self.perform_create(serializer)
        self.get_success_headers(serializer.data)

    def perform_create(self, serializer: get_serializer):
        serializer.save()

    def get_success_headers(self, data):
        return {}

class ListModelMixin:
    def list(self, request):
        queryset = self.get_queryset()
        self.filter_queryset(queryset)
        self.paginate_queryset(queryset)
        queryset.count()
        return self.get_paginated_response(self.get_serializer().data)

class RetrieveModelMixin:
    def retrieve(self, request):
        self.get_object()
        return self.get_serializer().data

class UpdateModelMixin:
    def update(self, request):
        self.get_object()
        serializer = self.get_serializer()
        serializer.is_valid()
        self.perform_update(serializer)
        return serializer.data

    def perform_update(self, serializer: get_serializer):
        serializer.save()

    def partial_update(self, request):
        return self.update(request)

class DestroyModelMixin:
    def destroy(self, request):
        self.perform_destroy(self.get_object())

    def perform_destroy(self, instance: get_object):
        instance.delete()
""",
    "rest_framework/viewsets.py": """
from rest_framework import generics, mixins, views

class ViewSetMixin:
    pass

class ViewSet(ViewSetMixin, views.APIView):
    pass

class GenericViewSet(ViewSetMixin, generics.GenericAPIView):
    pass

class ReadOnlyModelViewSet(mixins.RetrieveModelMixin, mixins.ListModelMixin, GenericViewSet):
    pass

class ModelViewSet(mixins.CreateModelMixin, mixins.RetrieveModelMixin, mixins.UpdateModelMixin,
                   mixins.DestroyModelMixin, mixins.ListModelMixin, GenericViewSet):
    pass
""",
    # The methods that belong to single fields are added by chain.py.
    "rest_framework/serializers.py": """
class BaseSerializer:
    def is_valid(self, raise_exception=False):
        return self.run_validation()

    def run_validation(self):
        self.to_internal_value({})
        return self.validate({})

    def to_internal_value(self, data):
        return data

    def validate(self, attrs):
        return attrs

    def save(self, **kwargs):
        self.create({})
        self.update(None, {})

    def create(self, validated_data):
        return None

    def update(self, instance, validated_data):
        return None

    @property
    def data(self):
        return self.to_representation(None)

    def to_representation(self, instance):
        return {}

class Serializer(BaseSerializer):
    pass

class ModelSerializer(Serializer):
    def create(self, validated_data):
        return self.Meta.model.objects.create()

    def update(self, instance: _row, validated_data):
        instance.save()
        return instance

    def to_representation(self, instance: _row):
        return self.Meta.model

    def _row(self):
        return self.Meta.model.objects.get()

class HyperlinkedModelSerializer(ModelSerializer):
    pass
"""}


def known(texts: dict[str, str]) -> dict[str, str]:
    """The files to read along with a project."""
    if any(path.endswith("rest_framework/__init__.py") for path in texts) \
            or not any("rest_framework" in text for text in texts.values()):
        return {}
    return REST_FRAMEWORK
