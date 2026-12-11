from django import forms
from django.contrib import admin
from django.utils.html import format_html

from . import whatsapp
from .models import Invitation, InvitationMessage, InvitationMessageTemplate, InvitationMessageTrigger

class InvitationAdmin(admin.ModelAdmin):
    list_display = ('student', 'account', 'role', 'status', 'invited_by', 'created_at')
    list_filter = ('role', 'status', 'created_at')
    search_fields = ('email', 'invited_by__full_name', 'invited_by__email')
    ordering = ('-created_at',)
    
    fieldsets = (
        (None, {'fields': ('email', 'role', 'status')}),
        ('Invitation Details', {'fields': ('student', 'account', 'activated_at', 'invited_by', 'extra_data')}),
        ('Metadata', {'fields': ('created_at', 'updated_at')}),
    )
    readonly_fields = ('student', 'account', 'activated_at', 'created_at', 'updated_at')

admin.site.register(Invitation, InvitationAdmin)


# ------------------------------------------------------- WhatsApp login details
# Where the login-details messages are configured (invitations.whatsapp): the
# wording of each template, checked and previewed here, and which template each
# credentials event uses and whether it sends by itself. Messages are a record only.

class InvitationMessageTemplateForm(forms.ModelForm):
    class Meta:
        model = InvitationMessageTemplate
        fields = ('key', 'name', 'body', 'provider_refs')
        help_texts = {
            'body': 'Placeholders: ' + ', '.join('{{%s}}' % name for name in whatsapp.VARIABLES)
                    + '. **text** is bold. It must match the template approved with the WhatsApp provider word for word.',
            'provider_refs': 'The approved provider template of this version, per provider, e.g. '
                             '{"interakt": {"name": "student_invitation_v2"}}. Version 1 may instead use '
                             'COMMUNICATIONS_INTERAKT_TEMPLATE_<KEY>. Cleared when the wording changes, unless changed '
                             'in the same save.',
        }

    def clean_body(self):
        body = self.cleaned_data['body']
        problems = whatsapp.template_problems(body)
        if problems:
            raise forms.ValidationError(problems)
        return body

    def clean_provider_refs(self):
        refs = self.cleaned_data.get('provider_refs') or {}
        if not isinstance(refs, dict) or not all(isinstance(ref, dict) for ref in refs.values()):
            raise forms.ValidationError('An object of objects, one per provider: {"interakt": {"name": "..."}}.')
        return refs


@admin.register(InvitationMessageTemplate)
class InvitationMessageTemplateAdmin(admin.ModelAdmin):
    form = InvitationMessageTemplateForm
    list_display = ('key', 'name', 'version', 'updated_at', 'updated_by')
    fields = ('key', 'name', 'body', 'preview', 'provider_refs', 'version', 'updated_at', 'updated_by')
    readonly_fields = ('preview', 'version', 'updated_at', 'updated_by')

    def get_readonly_fields(self, request, obj=None):
        # The key names the template in the environment's settings: fixed once saved.
        return (*self.readonly_fields, 'key') if obj else self.readonly_fields

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description='Preview (sample student, password masked)')
    def preview(self, obj):
        if not obj or not obj.body:
            return '—'
        try:
            text = whatsapp.render(obj.body, whatsapp.sample_values())
        except whatsapp.MissingValue as exc:
            text = str(exc)
        return format_html('<pre style="white-space: pre-wrap; margin: 0">{}</pre>', text)

    def save_model(self, request, obj, form, change):
        stored = InvitationMessageTemplate.objects.filter(pk=obj.pk).first() if change else None
        if stored and stored.body != obj.body:
            obj.version = stored.version + 1
            # The approved template of the old wording never carries the new one.
            if obj.provider_refs == stored.provider_refs:
                obj.provider_refs = {}
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(InvitationMessageTrigger)
class InvitationMessageTriggerAdmin(admin.ModelAdmin):
    list_display = ('event', 'template', 'auto_send', 'updated_at', 'updated_by')
    list_editable = ('template', 'auto_send')
    fields = ('event', 'template', 'auto_send', 'updated_at', 'updated_by')
    readonly_fields = ('event', 'updated_at', 'updated_by')

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(InvitationMessage)
class InvitationMessageAdmin(admin.ModelAdmin):
    """The record of every login-details message: read-only (the password is never part of it)."""
    list_display = ('created_at', 'invitation', 'event', 'status', 'attempt_count', 'sent_at', 'failure_code')
    list_filter = ('status', 'event')
    ordering = ('-created_at',)

    def get_readonly_fields(self, request, obj=None):
        return [field.name for field in self.model._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
