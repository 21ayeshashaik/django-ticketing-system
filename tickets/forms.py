from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UserCreationForm

from .models import Comment, Team, TeamMembership, Ticket, TicketCategory, UserProfile

User = get_user_model()


class RegistrationForm(UserCreationForm):
    email = forms.EmailField(required=True)
    first_name = forms.CharField(max_length=150, required=False)
    last_name = forms.CharField(max_length=150, required=False)

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username", "first_name", "last_name", "email")


class StaffUserCreateForm(UserCreationForm):
    email = forms.EmailField(required=True)
    role = forms.ChoiceField(choices=UserProfile.Role.choices)

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username", "first_name", "last_name", "email")

    def save(self, commit=True):
        user = super().save(commit=commit)
        if commit:
            user.profile.role = self.cleaned_data["role"]
            user.profile.save(update_fields=["role", "updated_at"])
        return user


class TicketForm(forms.ModelForm):
    attachment = forms.FileField(required=False)

    class Meta:
        model = Ticket
        fields = ["title", "description", "category", "priority"]
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": "Summarize your issue"}),
            "description": forms.Textarea(
                attrs={"placeholder": "Describe what happened and what you expected", "rows": 6}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].queryset = TicketCategory.objects.filter(is_active=True)
        self.fields["category"].required = False

    def clean_attachment(self):
        file_obj = self.cleaned_data.get("attachment")
        if file_obj:
            from .models import validate_attachment_file

            validate_attachment_file(file_obj)
        return file_obj


class TicketEditForm(forms.ModelForm):
    class Meta:
        model = Ticket
        fields = ["title", "description", "category"]


class CommentForm(forms.ModelForm):
    attachment = forms.FileField(required=False)
    is_internal = forms.BooleanField(required=False, label="Internal note (staff only)")

    class Meta:
        model = Comment
        fields = ["content"]
        widgets = {
            "content": forms.Textarea(
                attrs={"placeholder": "Write a reply...", "rows": 4, "required": True}
            )
        }

    def __init__(self, *args, staff=False, **kwargs):
        super().__init__(*args, **kwargs)
        if not staff:
            self.fields.pop("is_internal")
        self.staff = staff

    def clean_attachment(self):
        file_obj = self.cleaned_data.get("attachment")
        if file_obj:
            from .models import validate_attachment_file

            validate_attachment_file(file_obj)
        return file_obj


class AssignmentForm(forms.Form):
    assigned_agent = forms.ModelChoiceField(
        queryset=User.objects.none(), required=False, empty_label="Unassigned"
    )
    assigned_team = forms.ModelChoiceField(
        queryset=Team.objects.filter(is_active=True), required=False, empty_label="No team"
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["assigned_agent"].queryset = User.objects.filter(
            is_active=True, profile__role__in=[UserProfile.Role.AGENT, UserProfile.Role.TEAM_LEAD]
        ).order_by("username")


class PriorityForm(forms.Form):
    priority = forms.ChoiceField(choices=Ticket.Priority.choices)


class StatusForm(forms.Form):
    status = forms.ChoiceField(choices=Ticket.Status.choices)


class TeamForm(forms.ModelForm):
    class Meta:
        model = Team
        fields = ["name", "description", "is_active"]


class UserRoleForm(forms.ModelForm):
    class Meta:
        model = UserProfile
        fields = ["role"]


class TeamMembershipForm(forms.ModelForm):
    class Meta:
        model = TeamMembership
        fields = ["user", "team", "is_lead"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["user"].queryset = User.objects.filter(is_active=True).order_by("username")
        self.fields["team"].queryset = Team.objects.filter(is_active=True)


class ProfileForm(forms.ModelForm):
    first_name = forms.CharField(max_length=150, required=False)
    last_name = forms.CharField(max_length=150, required=False)
    email = forms.EmailField(required=True)

    class Meta:
        model = UserProfile
        fields = ["phone"]

    def __init__(self, *args, user, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        self.fields["first_name"].initial = user.first_name
        self.fields["last_name"].initial = user.last_name
        self.fields["email"].initial = user.email

    def save(self, commit=True):
        profile = super().save(commit=False)
        self.user.first_name = self.cleaned_data["first_name"]
        self.user.last_name = self.cleaned_data["last_name"]
        self.user.email = self.cleaned_data["email"]
        if commit:
            self.user.save()
            profile.save()
        return profile
