from django.contrib import admin
from django.shortcuts import redirect

from .models import SiteOptions


@admin.register(SiteOptions)
class SiteOptionsAdmin(admin.ModelAdmin):
    fields = ("registration_open", "public_books", "updated_at")
    readonly_fields = ("updated_at",)

    def changelist_view(self, request, extra_context=None):
        # The site has one settings record. Open it directly from the admin index.
        if request.method == "GET" and self.has_view_or_change_permission(request):
            options = SiteOptions.current()
            if options.pk:
                return redirect("admin:accounts_siteoptions_change", options.pk)
        return super().changelist_view(request, extra_context)

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        if not request.user.is_superuser:
            return (*fields, "public_books")
        return fields

    def has_add_permission(self, request):
        return super().has_add_permission(request) and not SiteOptions.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False
