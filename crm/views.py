"""API leadów CRM dla panelu React."""

import json
import re
from datetime import date

from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .models import CrmMessageSettings, Lead

JSON_DUMPS = {'ensure_ascii': False}

TEXT_FIELDS = (
    'nazwa_placowki',
    'typ_pieczy_zastepczej',
    'wojewodztwo',
    'miejscowosc',
    'kod_pocztowy',
    'ulica',
    'osoba_prowadzaca',
    'telefon',
    'email',
    'wiek_dzieci',
    'opis_placowki',
    'url_placowki',
)

SKIP_EXISTS = 'Placówka o tym ID już istnieje.'
SKIP_DUPLICATE_IN_FILE = 'To ID placówki powtarza się w pliku.'
SKIP_INVALID_ID = 'Nieprawidłowe ID placówki.'
SKIP_NOT_OBJECT = 'Wiersz nie jest obiektem.'

_INTEGER_TEXT = re.compile(r'-?\d+')


def _json_error(detail, status):
    return JsonResponse({'detail': detail}, status=status, json_dumps_params=JSON_DUMPS)


def _require_admin(request):
    if not request.user.is_authenticated:
        return _json_error('Authentication required', 401)
    if not request.user.is_superuser:
        return _json_error('Brak uprawnień.', 403)
    return None


def _read_json(request):
    try:
        if not request.body:
            return {}, None
        return json.loads(request.body), None
    except json.JSONDecodeError:
        return None, _json_error('Nieprawidłowy JSON.', 400)


def _store_text(value):
    if value is None:
        return None
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (int, float)):
        return str(value)
    return str(value)


def _export_text(value):
    if value is None:
        return None
    stripped = value.lstrip()
    if stripped.startswith('{') or stripped.startswith('['):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return value
        if isinstance(parsed, (dict, list)):
            return parsed
    return value


def _store_liczba_dzieci(value):
    if value is None:
        return None
    if isinstance(value, str) and value.strip() == '':
        return None
    if isinstance(value, bool):
        return json.dumps(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return json.dumps(value)
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _export_liczba_dzieci(value):
    if value is None or value == '':
        return None
    if _INTEGER_TEXT.fullmatch(value):
        return int(value)
    return _export_text(value)


def parse_facility_id(value):
    """Brak i pusty string to NULL. Zwraca (id, komunikat błędu)."""
    if value is None:
        return None, None
    if isinstance(value, bool):
        return None, SKIP_INVALID_ID
    if isinstance(value, int):
        return value, None
    if isinstance(value, float):
        if value.is_integer():
            return int(value), None
        return None, SKIP_INVALID_ID
    if isinstance(value, str):
        stripped = value.strip()
        if stripped == '':
            return None, None
        if _INTEGER_TEXT.fullmatch(stripped):
            return int(stripped), None
        return None, SKIP_INVALID_ID
    return None, SKIP_INVALID_ID


def lead_to_dict(lead):
    payload = {
        'id': lead.id,
        'id_placowki': lead.id_placowki,
        'liczba_dzieci': _export_liczba_dzieci(lead.liczba_dzieci),
        'status': lead.status,
        'last_contact_at': lead.last_contact_at.isoformat() if lead.last_contact_at else None,
        'created_at': lead.created_at.isoformat() if lead.created_at else None,
        'updated_at': lead.updated_at.isoformat() if lead.updated_at else None,
    }
    for field in TEXT_FIELDS:
        payload[field] = _export_text(getattr(lead, field))
    return payload


def _fields_from_row(row):
    fields = {'liczba_dzieci': _store_liczba_dzieci(row.get('liczba_dzieci'))}
    for field in TEXT_FIELDS:
        fields[field] = _store_text(row.get(field)) if field in row else None
    return fields


def _extract_rows(data):
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get('leads'), list):
        return data['leads']
    return None


@require_GET
def api_list_leads(request):
    denied = _require_admin(request)
    if denied:
        return denied
    leads = Lead.objects.all()
    return JsonResponse(
        {'leads': [lead_to_dict(lead) for lead in leads]},
        json_dumps_params=JSON_DUMPS,
    )


@require_POST
def api_add_lead(request):
    denied = _require_admin(request)
    if denied:
        return denied

    data, error = _read_json(request)
    if error:
        return error
    if not isinstance(data, dict):
        return _json_error('Oczekiwano obiektu leada.', 400)

    facility_id, id_error = parse_facility_id(data.get('id_placowki'))
    if id_error:
        return _json_error(id_error, 400)

    fields = _fields_from_row(data)
    name = fields.get('nazwa_placowki')
    if name is None or not str(name).strip():
        return _json_error('Nazwa placówki jest wymagana.', 400)

    if facility_id is not None and Lead.objects.filter(id_placowki=facility_id).exists():
        return _json_error(SKIP_EXISTS, 400)

    try:
        lead = Lead.objects.create(id_placowki=facility_id, status=Lead.Status.NEW, **fields)
    except IntegrityError:
        return _json_error(SKIP_EXISTS, 400)

    return JsonResponse(
        {'status': 'success', 'lead': lead_to_dict(lead)},
        json_dumps_params=JSON_DUMPS,
    )


@require_POST
def api_import_leads(request):
    denied = _require_admin(request)
    if denied:
        return denied

    data, error = _read_json(request)
    if error:
        return error

    rows = _extract_rows(data)
    if rows is None:
        return _json_error('Oczekiwano tablicy leadów.', 400)

    existing_ids = set(
        Lead.objects.exclude(id_placowki__isnull=True).values_list('id_placowki', flat=True)
    )
    seen_ids = set()
    inserted = []
    skipped = []

    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            skipped.append({
                'index': index,
                'id_placowki': None,
                'nazwa_placowki': None,
                'reason': SKIP_NOT_OBJECT,
            })
            continue

        facility_id, id_error = parse_facility_id(row.get('id_placowki'))
        nazwa = row.get('nazwa_placowki')
        if isinstance(nazwa, str):
            nazwa_label = nazwa
        elif nazwa is None:
            nazwa_label = None
        else:
            nazwa_label = _store_text(nazwa)

        if id_error:
            skipped.append({
                'index': index,
                'id_placowki': None,
                'nazwa_placowki': nazwa_label,
                'reason': id_error,
            })
            continue

        if facility_id is not None and facility_id in existing_ids:
            skipped.append({
                'index': index,
                'id_placowki': facility_id,
                'nazwa_placowki': nazwa_label,
                'reason': SKIP_EXISTS,
            })
            continue

        if facility_id is not None and facility_id in seen_ids:
            skipped.append({
                'index': index,
                'id_placowki': facility_id,
                'nazwa_placowki': nazwa_label,
                'reason': SKIP_DUPLICATE_IN_FILE,
            })
            continue

        fields = _fields_from_row(row)
        try:
            with transaction.atomic():
                lead = Lead.objects.create(
                    id_placowki=facility_id,
                    status=Lead.Status.NEW,
                    **fields,
                )
        except IntegrityError:
            skipped.append({
                'index': index,
                'id_placowki': facility_id,
                'nazwa_placowki': nazwa_label,
                'reason': SKIP_EXISTS,
            })
            if facility_id is not None:
                existing_ids.add(facility_id)
            continue

        if facility_id is not None:
            seen_ids.add(facility_id)
            existing_ids.add(facility_id)
        inserted.append(lead_to_dict(lead))

    return JsonResponse(
        {
            'status': 'success',
            'inserted': inserted,
            'skipped': skipped,
        },
        json_dumps_params=JSON_DUMPS,
    )


@require_POST
def api_update_lead_status(request, lead_id):
    denied = _require_admin(request)
    if denied:
        return denied

    lead = Lead.objects.filter(pk=lead_id).first()
    if lead is None:
        return _json_error('Nie znaleziono leada.', 404)

    data, error = _read_json(request)
    if error:
        return error
    if not isinstance(data, dict):
        return _json_error('Oczekiwano obiektu.', 400)

    status = data.get('status')
    valid = {choice for choice, _label in Lead.Status.choices}
    if status not in valid:
        return _json_error('Nieprawidłowy status.', 400)

    lead.status = status
    lead.save(update_fields=['status', 'updated_at'])
    return JsonResponse(
        {'status': 'success', 'lead': lead_to_dict(lead)},
        json_dumps_params=JSON_DUMPS,
    )


_CONTACT_DATE = re.compile(r'\d{4}-\d{2}-\d{2}')


def _parse_last_contact_at(value):
    if value is None or value == '':
        return None, None
    if not isinstance(value, str) or _CONTACT_DATE.fullmatch(value) is None:
        return None, _json_error('Nieprawidłowa data ostatniego kontaktu.', 400)
    try:
        return date.fromisoformat(value), None
    except ValueError:
        return None, _json_error('Nieprawidłowa data ostatniego kontaktu.', 400)


@require_POST
def api_update_lead_last_contact(request, lead_id):
    denied = _require_admin(request)
    if denied:
        return denied

    lead = Lead.objects.filter(pk=lead_id).first()
    if lead is None:
        return _json_error('Nie znaleziono leada.', 404)

    data, error = _read_json(request)
    if error:
        return error
    if not isinstance(data, dict):
        return _json_error('Oczekiwano obiektu.', 400)
    if 'last_contact_at' not in data:
        return _json_error('Brak daty ostatniego kontaktu.', 400)

    parsed, parse_error = _parse_last_contact_at(data.get('last_contact_at'))
    if parse_error:
        return parse_error

    lead.last_contact_at = parsed
    lead.save(update_fields=['last_contact_at', 'updated_at'])
    return JsonResponse(
        {'status': 'success', 'lead': lead_to_dict(lead)},
        json_dumps_params=JSON_DUMPS,
    )


MESSAGE_SETTING_FIELDS = (
    'proposal_subject',
    'proposal_body',
    'reminder_subject',
    'reminder_body',
)
MESSAGE_SUBJECT_FIELDS = frozenset({'proposal_subject', 'reminder_subject'})
MESSAGE_SUBJECT_MAX_LENGTH = 200


def _message_settings_dict(settings_row):
    return {field: getattr(settings_row, field) for field in MESSAGE_SETTING_FIELDS}


@require_http_methods(['GET', 'POST', 'PUT'])
def api_crm_message_settings(request):
    denied = _require_admin(request)
    if denied:
        return denied

    settings_row = CrmMessageSettings.get_solo()
    if request.method == 'GET':
        return JsonResponse(_message_settings_dict(settings_row), json_dumps_params=JSON_DUMPS)

    data, error = _read_json(request)
    if error:
        return error
    if not isinstance(data, dict):
        return _json_error('Oczekiwano obiektu.', 400)

    updated = []
    for field in MESSAGE_SETTING_FIELDS:
        if field not in data:
            continue
        value = data[field]
        if value is None:
            value = ''
        if not isinstance(value, str):
            return _json_error('Pola szablonów muszą być tekstem.', 400)
        if field in MESSAGE_SUBJECT_FIELDS and len(value) > MESSAGE_SUBJECT_MAX_LENGTH:
            return _json_error('Tytuł może mieć co najwyżej 200 znaków.', 400)
        setattr(settings_row, field, value)
        updated.append(field)

    if updated:
        settings_row.save(update_fields=updated)

    return JsonResponse(
        {'status': 'success', **_message_settings_dict(settings_row)},
        json_dumps_params=JSON_DUMPS,
    )
