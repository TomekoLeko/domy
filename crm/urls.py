from django.urls import path

from . import views

urlpatterns = [
    path(
        'api/admin/crm/message-settings/',
        views.api_crm_message_settings,
        name='api_crm_message_settings',
    ),
    path('api/admin/leads/', views.api_list_leads, name='api_list_leads'),
    path('api/admin/leads/add/', views.api_add_lead, name='api_add_lead'),
    path('api/admin/leads/import/', views.api_import_leads, name='api_import_leads'),
    path(
        'api/admin/leads/<int:lead_id>/status/',
        views.api_update_lead_status,
        name='api_update_lead_status',
    ),
    path(
        'api/admin/leads/<int:lead_id>/last-contact/',
        views.api_update_lead_last_contact,
        name='api_update_lead_last_contact',
    ),
]
