from django.contrib import admin

from .models import Lead


@admin.register(Lead)
class LeadAdmin(admin.ModelAdmin):
    list_display = (
        'nazwa_placowki',
        'id_placowki',
        'miejscowosc',
        'wojewodztwo',
        'status',
        'updated_at',
    )
    list_filter = ('status', 'wojewodztwo')
    search_fields = ('nazwa_placowki', 'osoba_prowadzaca', 'email', 'miejscowosc')
