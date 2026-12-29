"""What Django and Django REST framework do by themselves, written as small
Python packages of the same names.

``class Posts(ModelViewSet)`` with a queryset and a serializer answers six
endpoints without a function in the project. Read together with the project,
these classes lead from ``list`` to its ``get_queryset``, and from ``create``
to the ``perform_create``, the serializer and the model it has. Only what can
lead back into a project is written down. Nothing here is shown: a step in
these files becomes part of what called it (``chain._folded``).

An annotation here names the method of the same class that gives such a value.
It also holds for the parameters of methods that a project puts in the place
of these. What the settings of a project name, such as the class of its users,
is written into these files (``_filled``).
"""

from __future__ import annotations

import ast
import re

from .words import is_test_path

REST_FRAMEWORK = {
    "rest_framework/__init__.py": "",
    "rest_framework/views.py": """
from django.views.generic.base import View
$REST

class APIView(View):
    authentication_classes = $AUTHENTICATION
    permission_classes = $PERMISSION
    throttle_classes = $THROTTLE

    def dispatch(self, request):
        self.initial(request)

    def initial(self, request):
        self.perform_authentication(request)
        self.check_permissions(request)
        self.check_throttles(request)

    def perform_authentication(self, request):
        self.get_authenticators()

    def get_authenticators(self):
        return self.authentication_classes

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
$REST

class GenericAPIView(views.APIView):
    queryset = None
    serializer_class = None
    filter_backends = $FILTER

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
""",
    "rest_framework/authentication.py": """
from django.contrib.auth import _User, authenticate
from rest_framework.authtoken.models import Token

class BaseAuthentication:
    def authenticate(self, request):
        return None

class SessionAuthentication(BaseAuthentication):
    def authenticate(self, request):
        request.user

class RemoteUserAuthentication(BaseAuthentication):
    def authenticate(self, request):
        authenticate(request)

class BasicAuthentication(BaseAuthentication):
    def authenticate(self, request):
        return self.authenticate_credentials(None, None, request)

    def authenticate_credentials(self, userid, password, request=None):
        authenticate(request)

class TokenAuthentication(BaseAuthentication):
    model = Token

    def get_model(self):
        return self.model

    def authenticate(self, request):
        return self.authenticate_credentials(None)

    def authenticate_credentials(self, key):
        self.get_model().objects.get()
        _User.objects.get()
"""}


# "$USER" and the like stand for what the settings of the project say.
DJANGO = {
    "django/__init__.py": "",
    "django/shortcuts.py": """
$CONTEXT_IMPORTS

def render(request, template_name=None, context=None):
    $CONTEXT
""",
    "django/template/__init__.py": "",
    "django/template/response.py": """
from django.shortcuts import render

class TemplateResponse:
    def __init__(self, request, template=None, context=None):
        render(request)
""",
    "django/contrib/__init__.py": "",
    "django/contrib/auth/__init__.py": """
$USER_IMPORT
$BACKENDS_IMPORT

def get_user_model():
    return _User

def authenticate(request=None, **credentials):
    $BACKENDS
    $USUAL_BACKEND
    return _User()

def login(request, user, backend=None):
    _User.objects.get().save()

def logout(request):
    request.user

def update_session_auth_hash(request, user):
    pass
""",
    "django/contrib/auth/decorators.py": """
def login_required(function=None, redirect_field_name=None, login_url=None):
    def wrapper(request):
        request.user
    return wrapper

def user_passes_test(test_func, login_url=None, redirect_field_name=None):
    def decorator(view):
        def wrapper(request):
            request.user
        return wrapper
    return decorator

def permission_required(perm, login_url=None, raise_exception=False):
    def decorator(view):
        def wrapper(request):
            request.user.has_perms()
        return wrapper
    return decorator
""",
    "django/contrib/syndication/__init__.py": "",
    "django/contrib/syndication/views.py": """
class Feed:
    def __call__(self, request):
        self.get_feed(self.get_object(request), request)

    def get_object(self, request):
        return None

    def get_feed(self, obj: get_object, request):
        $FEED
""",
    "django/contrib/admin/__init__.py": "",
    "django/contrib/admin/views/__init__.py": "",
    "django/contrib/admin/views/decorators.py": """
def staff_member_required(view=None, redirect_field_name=None, login_url=None):
    def wrapper(request):
        request.user
    return wrapper
""",
    "django/contrib/auth/mixins.py": """
from django.views.generic.base import _Dispatching

class AccessMixin(_Dispatching):
    pass

class LoginRequiredMixin(AccessMixin):
    def dispatch(self, request):
        self.request.user
        return super().dispatch(request)

class PermissionRequiredMixin(AccessMixin):
    def get_permission_required(self):
        return ()

    def has_permission(self):
        self.get_permission_required()
        return self.request.user.has_perms()

    def dispatch(self, request):
        self.has_permission()
        return super().dispatch(request)

class UserPassesTestMixin(AccessMixin):
    def test_func(self):
        pass

    def get_test_func(self):
        return self.test_func

    def dispatch(self, request):
        self.get_test_func()()
        return super().dispatch(request)
""",
    "django/contrib/auth/forms.py": """
from django import forms
from django.contrib.auth import _User, authenticate

class AuthenticationForm(forms.Form):
    def clean(self):
        authenticate(None)
        self.confirm_login_allowed(self.get_user())

    def confirm_login_allowed(self, user: get_user):
        pass

    def get_user(self):
        return _User.objects.get()

class BaseUserCreationForm(forms.ModelForm):
    class Meta:
        model = _User

class UserCreationForm(BaseUserCreationForm):
    def clean_username(self):
        _User.objects.filter().exists()

class UserChangeForm(forms.ModelForm):
    class Meta:
        model = _User

class SetPasswordForm(forms.Form):
    def save(self, commit=True):
        if commit:
            _User.objects.get().save()
        return _User.objects.get()

class PasswordChangeForm(SetPasswordForm):
    pass

class AdminPasswordChangeForm(SetPasswordForm):
    pass

class PasswordResetForm(forms.Form):
    def get_users(self, email):
        return _User.objects.filter()

    def save(self):
        self.get_users(None)
""",
    "django/contrib/auth/views.py": """
from django.contrib.auth import _User, login, logout
from django.contrib.auth.forms import AuthenticationForm, PasswordChangeForm, PasswordResetForm, SetPasswordForm
from django.contrib.auth.mixins import LoginRequiredMixin
from django.views.generic.base import TemplateView
from django.views.generic.edit import FormView

class LoginView(FormView):
    form_class = AuthenticationForm
    authentication_form = None

    def get_form_class(self):
        return self.authentication_form or self.form_class

    def form_valid(self, form: get_form):
        login(self.request, form.get_user())

class LogoutView(TemplateView):
    def post(self, request):
        logout(request)

class PasswordResetView(FormView):
    form_class = PasswordResetForm

    def form_valid(self, form: get_form):
        form.save()

class PasswordResetDoneView(TemplateView):
    pass

class PasswordResetConfirmView(FormView):
    form_class = SetPasswordForm

    def dispatch(self, request):
        self.get_user(None)

    def get_user(self, uidb64):
        return _User.objects.get()

    def form_valid(self, form: get_form):
        form.save()

class PasswordResetCompleteView(TemplateView):
    pass

class PasswordChangeView(LoginRequiredMixin, FormView):
    form_class = PasswordChangeForm

    def form_valid(self, form: get_form):
        form.save()

class PasswordChangeDoneView(LoginRequiredMixin, TemplateView):
    pass
""",
    # What a form does for its fields is added by chain.py.
    "django/forms/__init__.py": """
from django.forms.models import BaseModelForm, ModelForm

class BaseForm:
    def is_valid(self):
        return self.errors

    @property
    def errors(self):
        self.full_clean()
        return None

    def full_clean(self):
        self._clean_fields()
        self.clean()
        self._post_clean()

    def _clean_fields(self):
        pass

    def _options(self):
        pass

    def clean(self):
        return {}

    def _post_clean(self):
        pass

class Form(BaseForm):
    pass
""",
    "django/forms/models.py": """
from django.forms import BaseForm

class BaseModelForm(BaseForm):
    @property
    def instance(self):
        return self.Meta.model()

    def _post_clean(self):
        self.Meta.model().clean()

    def _save_m2m(self):
        pass

    def save_m2m(self):
        self._save_m2m()

    def save(self, commit=True):
        self.errors
        if commit:
            self.Meta.model().save()
            self._save_m2m()
        return self.Meta.model()

class ModelForm(BaseModelForm):
    pass
""",
    "django/views/__init__.py": """
from django.views.generic.base import View
""",
    "django/views/generic/__init__.py": """
from django.views.generic.base import RedirectView, TemplateView, View
from django.views.generic.detail import DetailView
from django.views.generic.edit import CreateView, DeleteView, FormView, UpdateView
from django.views.generic.list import ListView
""",
    "django/views/generic/base.py": """
from django.shortcuts import render

class _Dispatching:
    def dispatch(self, request):
        pass

class View(_Dispatching):
    def setup(self, request):
        pass

class ContextMixin:
    def get_context_data(self, **kwargs):
        return {}

class TemplateResponseMixin:
    def render_to_response(self, context):
        self.get_template_names()
        render(self.request)

    def get_template_names(self):
        return []

class TemplateView(TemplateResponseMixin, ContextMixin, View):
    def get(self, request):
        return self.render_to_response(self.get_context_data())

class RedirectView(View):
    def get_redirect_url(self):
        return None

    def get(self, request):
        self.get_redirect_url()

    def post(self, request):
        return self.get(request)
""",
    "django/views/generic/detail.py": """
from django.views.generic.base import ContextMixin, TemplateResponseMixin, View

class SingleObjectMixin(ContextMixin):
    model = None
    queryset = None

    def get_object(self, queryset: get_queryset = None):
        return self.get_queryset().get()

    def get_queryset(self):
        if self.queryset is None:
            return self.model.objects.all()
        return self.queryset.all()

class BaseDetailView(SingleObjectMixin, View):
    def get(self, request):
        self.object = self.get_object()
        return self.render_to_response(self.get_context_data())

class SingleObjectTemplateResponseMixin(TemplateResponseMixin):
    pass

class DetailView(SingleObjectTemplateResponseMixin, BaseDetailView):
    pass
""",
    "django/views/generic/list.py": """
from django.views.generic.base import ContextMixin, TemplateResponseMixin, View

class MultipleObjectMixin(ContextMixin):
    model = None
    queryset = None

    def get_queryset(self):
        if self.queryset is None:
            return self.model.objects.all()
        return self.queryset.all()

    def get_context_data(self, **kwargs):
        self.object_list.count()
        return super().get_context_data()

class BaseListView(MultipleObjectMixin, View):
    def get(self, request):
        self.object_list = self.get_queryset()
        return self.render_to_response(self.get_context_data())

class MultipleObjectTemplateResponseMixin(TemplateResponseMixin):
    pass

class ListView(MultipleObjectTemplateResponseMixin, BaseListView):
    pass
""",
    "django/views/generic/edit.py": """
from django.views.generic.base import ContextMixin, TemplateResponseMixin, View
from django.views.generic.detail import BaseDetailView, SingleObjectMixin, SingleObjectTemplateResponseMixin

class FormMixin(ContextMixin):
    form_class = None

    def get_initial(self):
        return {}

    def get_form_class(self):
        return self.form_class

    def get_form(self, form_class: get_form_class = None):
        self.get_form_kwargs()
        return self.get_form_class()()

    def get_form_kwargs(self):
        self.get_initial()
        return {}

    def get_success_url(self):
        return None

    def form_valid(self, form: get_form):
        self.get_success_url()

    def form_invalid(self, form: get_form):
        return self.render_to_response(self.get_context_data())

    def get_context_data(self, **kwargs):
        self.get_form()._options()
        return super().get_context_data()

class ModelFormMixin(FormMixin, SingleObjectMixin):
    def form_valid(self, form: get_form):
        self.object = form.save()
        self._save_made()
        return super().form_valid(form)

    def get_context_data(self, **kwargs):
        self._options()
        return super().get_context_data()

    # Of the form Django makes from ``model`` and ``fields``: chain.py.
    def _options(self):
        pass

    def _check_made(self):
        pass

    def _save_made(self):
        pass

class ProcessFormView(View):
    def get(self, request):
        return self.render_to_response(self.get_context_data())

    def post(self, request):
        form = self.get_form()
        self._check_made()
        if form.is_valid():
            return self.form_valid(form)
        return self.form_invalid(form)

    def _check_made(self):
        pass

class BaseFormView(FormMixin, ProcessFormView):
    pass

class FormView(TemplateResponseMixin, BaseFormView):
    pass

class BaseCreateView(ModelFormMixin, ProcessFormView):
    # Its address names no row, as a rule, and Django raises an error.
    def get_object(self, queryset=None):
        return self.model()

class CreateView(SingleObjectTemplateResponseMixin, BaseCreateView):
    pass

class BaseUpdateView(ModelFormMixin, ProcessFormView):
    def get(self, request):
        self.object = self.get_object()
        return super().get(request)

    def post(self, request):
        self.object = self.get_object()
        return super().post(request)

class UpdateView(SingleObjectTemplateResponseMixin, BaseUpdateView):
    pass

class DeletionMixin:
    def delete(self, request):
        self.object = self.get_object()
        self.get_success_url()
        self.object.delete()

    def post(self, request):
        return self.delete(request)

    def get_success_url(self):
        return None

class BaseDeleteView(DeletionMixin, FormMixin, BaseDetailView):
    def post(self, request):
        self.object = self.get_object()
        form = self.get_form()
        if form.is_valid():
            return self.form_valid(form)
        return self.form_invalid(form)

    def form_valid(self, form: get_form):
        self.get_success_url()
        self.object.delete()

class DeleteView(SingleObjectTemplateResponseMixin, BaseDeleteView):
    pass
"""}
_REST_DEFAULTS = {
    "AUTHENTICATION": ("rest_framework.authentication.SessionAuthentication",
                       "rest_framework.authentication.BasicAuthentication"),
    "PERMISSION": (), "THROTTLE": (), "FILTER": ()}


# What a feed asks a class for, each as a method or a plain name; for
# itself or, with "item_", for every entry.
_FEED = [*(f"{name}(None)" for name in (
    "title link description subtitle author_name author_email author_link categories feed_copyright feed_guid "
    "ttl items").split()), *(f"item_{name}(None)" for name in (
        "title link description guid author_name author_email author_link enclosures pubdate updateddate comments "
        "categories copyright").split()), "feed_extra_kwargs(None)", "item_extra_kwargs(None)",
         "get_context_data()"]


class Settings:
    """What the settings of a Django project name, from every file of
    them: those of development and of production are not told apart."""

    def __init__(self, texts: dict[str, str]) -> None:
        self.middleware: dict[str, tuple[str, int]] = {}  # name -> where it says so
        self.context: list[str] = []
        self.backends: list[str] = []
        self.texts = texts
        self.rest: dict[str, list[str]] = {}
        self.user = "django.contrib.auth.models.User"
        self.seen = False  # any settings at all
        for path, text in sorted(texts.items()):
            if is_test_path(path) or not re.search(
                    r"^\s*(MIDDLEWARE|TEMPLATES|REST_FRAMEWORK|AUTH_USER_MODEL|AUTHENTICATION_BACKENDS)\b", text, re.M):
                continue
            try:
                tree = ast.parse(text)
            except (SyntaxError, ValueError, RecursionError, MemoryError):
                continue
            self.seen = True
            for node in ast.walk(tree):
                self._read(node, path, texts)

    def _read(self, node: ast.AST, path: str, texts: dict[str, str]) -> None:
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr in ("append", "extend", "insert"):
            target, value = node.func.value, ast.List([*node.args[-1:]])
        elif isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            target, value = node.targets[0] if isinstance(node, ast.Assign) else node.target, node.value
        else:
            return
        if not isinstance(target, ast.Name) or value is None:
            return
        if target.id == "MIDDLEWARE":
            for part in _strings(value):
                self.middleware.setdefault(part.value, (path, part.lineno))
        elif target.id == "AUTHENTICATION_BACKENDS":
            self.backends += [p.value for p in _strings(value) if p.value not in self.backends]
        elif target.id == "AUTH_USER_MODEL" and isinstance(value, ast.Constant):
            self.user = _user(str(value.value), texts) or self.user
        elif target.id in ("TEMPLATES", "REST_FRAMEWORK"):
            for part in ast.walk(value):
                for key, given in zip(part.keys, part.values) if isinstance(part, ast.Dict) else ():
                    if not isinstance(key, ast.Constant):
                        continue
                    if key.value == "context_processors":
                        self.context += [p.value for p in _strings(given) if p.value not in self.context]
                    elif named := re.fullmatch(r"DEFAULT_(\w+?)_(?:CLASSES|BACKENDS)", str(key.value)):
                        self.rest[named[1]] = [p.value for p in _strings(given)]

    @property
    def signs_in(self) -> bool:
        """Whether a request has a user."""
        return any(name.endswith(("AuthenticationMiddleware", "RemoteUserMiddleware")) for name in self.middleware)

    @property
    def asks_users(self) -> bool:
        """Whether signing in reads the users by itself: not if every
        backend is one the project writes from nothing."""
        def own(name: str) -> bool:
            module, _, class_ = name.rpartition(".")
            place = module.replace(".", "/")
            start = re.compile(rf"^class {re.escape(class_)}\s*"
                               r"(\(\s*((\w+\.)*BaseBackend|object)?\s*,?\s*\))?\s*:", re.M)
            return any(start.search(text)
                       for path, text in self.texts.items()
                       if f"/{path}".endswith((f"/{place}.py", f"/{place}/__init__.py")))
        return not self.backends or not all(own(name) for name in self.backends)


def _strings(node: ast.AST) -> list[ast.Constant]:
    """The dotted names in a list, in the order they are written."""
    return sorted((part for part in ast.walk(node) if isinstance(part, ast.Constant)
                   and isinstance(part.value, str) and re.fullmatch(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)+", part.value)),
                  key=lambda part: (part.lineno, part.col_offset))


def _user(name: str, texts: dict[str, str]) -> str | None:
    """Where ``AUTH_USER_MODEL = "accounts.User"`` is defined."""
    app, _, model = name.rpartition(".")
    found = [path for path, text in texts.items() if not is_test_path(path)
             and re.search(rf"(?:^|/){re.escape(app)}/models(?:\.py|/.*\.py)$", path)
             and re.search(rf"^class {re.escape(model)}\b", text, re.M)]
    if len(found) != 1:
        return None
    return found[0].removesuffix(".py").removesuffix("/__init__").replace("/", ".") + "." + model


def _imports(names: list[str], start: str) -> tuple[str, list[str]]:
    """The lines importing some dotted names, and what they are called then."""
    as_ = [f"{start}{i}" for i in range(len(names))]
    return "\n".join("from {0} import {2} as {3}".format(*name.rpartition("."), new)
                     for name, new in zip(names, as_)), as_


def _filled(files: dict[str, str], settings: Settings) -> dict[str, str]:
    """The files with what the settings say."""
    words = {}
    words["USER_IMPORT"] = _imports([settings.user], "_User")[0].replace("_User0", "_User")
    imports, names = _imports(settings.context, "_context")
    words["CONTEXT_IMPORTS"] = imports
    words["CONTEXT"] = "\n    ".join([*(f"{name}(request)" for name in names), "pass"])
    imports, names = _imports([b for b in settings.backends if not b.startswith("django.")], "_Backend")
    words["BACKENDS_IMPORT"] = imports
    words["BACKENDS"] = "\n    ".join([*(f"{name}().authenticate(request)" for name in names), "pass"])
    words["USUAL_BACKEND"] = "_User.objects.get()" if settings.asks_users else "pass"
    words["FEED"] = "\n        ".join(f"self.{call}" for call in _FEED)
    lines = []
    for kind, usual in _REST_DEFAULTS.items():
        imports, names = _imports(settings.rest.get(kind, usual if settings.seen else ()), f"_{kind.title()}")
        lines.append(imports)
        words[kind] = f"[{', '.join(names)}]"
    words["REST"] = "\n".join(lines)
    return {path: re.sub(r"\$([A-Z_]+)", lambda m: words[m[1]], text) for path, text in files.items()}


def known(texts: dict[str, str]) -> tuple[dict[str, str], Settings | None]:
    """The files to read along with a project, and what its settings say."""
    def used(name: str) -> bool:
        return not any(path.endswith(f"{name}/__init__.py") for path in texts) \
            and any(f"from {name}" in text or f"import {name}" in text for text in texts.values())
    if not used("django"):
        return {}, None
    settings = Settings(texts)
    return _filled(DJANGO | (REST_FRAMEWORK if used("rest_framework") else {}), settings), settings
