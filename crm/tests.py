import json
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from crm.models import CrmMessageSettings, Lead


class LeadApiTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.superuser = User.objects.create_superuser(
            'crm-admin',
            'crm-admin@example.com',
            'secret',
        )
        self.client.force_login(self.superuser)

    def _post(self, url_name, payload, **kwargs):
        return self.client.post(
            reverse(url_name, kwargs=kwargs or None),
            data=json.dumps(payload),
            content_type='application/json',
        )

    def test_create_with_null_facility_id(self):
        first = self._post('api_add_lead', {
            'nazwa_placowki': 'Dom bez ID',
            'id_placowki': None,
            'email': None,
        })
        self.assertEqual(first.status_code, 200)
        first_lead = first.json()['lead']
        self.assertIsNone(first_lead['id_placowki'])
        self.assertEqual(first_lead['status'], Lead.Status.NEW)
        self.assertIsNone(first_lead['email'])
        self.assertIsNone(first_lead['last_contact_at'])

        second = self._post('api_add_lead', {
            'nazwa_placowki': 'Drugi dom bez ID',
            'id_placowki': '',
        })
        self.assertEqual(second.status_code, 200)
        self.assertIsNone(second.json()['lead']['id_placowki'])
        self.assertEqual(Lead.objects.filter(id_placowki__isnull=True).count(), 2)
        self.assertEqual(
            list(Lead.objects.filter(id_placowki__isnull=True).values_list('id_placowki', flat=True)),
            [None, None],
        )

    def test_unique_facility_id_rejected(self):
        created = self._post('api_add_lead', {
            'nazwa_placowki': 'Rodzinny Dom Dziecka',
            'id_placowki': 2288,
        })
        self.assertEqual(created.status_code, 200)

        duplicate = self._post('api_add_lead', {
            'nazwa_placowki': 'Inna nazwa',
            'id_placowki': '2288',
        })
        self.assertEqual(duplicate.status_code, 400)
        self.assertEqual(Lead.objects.filter(id_placowki=2288).count(), 1)
        lead = Lead.objects.get(id_placowki=2288)
        self.assertEqual(lead.nazwa_placowki, 'Rodzinny Dom Dziecka')

    def test_import_skips_existing_facility_and_inserts_new_without_changing_status(self):
        existing = Lead.objects.create(
            id_placowki=2288,
            nazwa_placowki='Stara nazwa',
            status=Lead.Status.IN_TALKS,
            email='stary@example.com',
        )

        response = self._post('api_import_leads', {
            'leads': [
                {
                    'id_placowki': 2288,
                    'nazwa_placowki': 'Nadpisana nazwa',
                    'email': 'nowy@example.com',
                    'status': 'lost',
                },
                {
                    'id_placowki': 9999,
                    'nazwa_placowki': 'Nowa placówka',
                    'status': 'client',
                    'liczba_dzieci': 4,
                },
                {
                    'nazwa_placowki': 'Bez identyfikatora',
                    'id_placowki': '  ',
                },
            ],
        })

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(len(body['inserted']), 2)
        self.assertEqual(len(body['skipped']), 1)
        self.assertEqual(body['skipped'][0]['id_placowki'], 2288)
        self.assertEqual(body['skipped'][0]['reason'], 'Placówka o tym ID już istnieje.')

        existing.refresh_from_db()
        self.assertEqual(existing.status, Lead.Status.IN_TALKS)
        self.assertEqual(existing.nazwa_placowki, 'Stara nazwa')
        self.assertEqual(existing.email, 'stary@example.com')

        created = Lead.objects.get(id_placowki=9999)
        self.assertEqual(created.status, Lead.Status.NEW)
        self.assertEqual(created.nazwa_placowki, 'Nowa placówka')
        self.assertEqual(created.liczba_dzieci, '4')
        self.assertIsNone(created.last_contact_at)

        without_id = Lead.objects.get(nazwa_placowki='Bez identyfikatora')
        self.assertIsNone(without_id.id_placowki)
        self.assertEqual(without_id.status, Lead.Status.NEW)
        self.assertFalse(Lead.objects.filter(status=Lead.Status.CLIENT).exists())
        self.assertFalse(Lead.objects.filter(status=Lead.Status.LOST).exists())

    def test_docs_leads_import_round_trip_then_skip_without_status_change(self):
        rows = json.loads((Path(settings.BASE_DIR) / 'docs' / 'leads.json').read_text())
        first = self._post('api_import_leads', rows)
        self.assertEqual(first.status_code, 200)
        body = first.json()
        self.assertEqual(len(body['inserted']), len(rows))
        self.assertEqual(body['skipped'], [])

        inserted_by_id = {item['id_placowki']: item for item in body['inserted']}
        for row in rows:
            saved = inserted_by_id[row['id_placowki']]
            for key, value in row.items():
                self.assertEqual(saved[key], value, key)
            self.assertEqual(saved['status'], Lead.Status.NEW)

        kept = Lead.objects.get(id_placowki=rows[0]['id_placowki'])
        kept.status = Lead.Status.CLIENT
        kept.save(update_fields=['status', 'updated_at'])

        second = self._post('api_import_leads', rows)
        self.assertEqual(second.status_code, 200)
        second_body = second.json()
        self.assertEqual(second_body['inserted'], [])
        self.assertEqual(len(second_body['skipped']), len(rows))
        self.assertTrue(all(
            item['reason'] == 'Placówka o tym ID już istnieje.'
            for item in second_body['skipped']
        ))

        kept.refresh_from_db()
        self.assertEqual(kept.status, Lead.Status.CLIENT)
        self.assertEqual(kept.nazwa_placowki, rows[0]['nazwa_placowki'])

    def test_last_contact_at_returned_and_updated(self):
        created = self._post('api_add_lead', {'nazwa_placowki': 'Dom z kontaktem'})
        self.assertEqual(created.status_code, 200)
        lead = created.json()['lead']
        self.assertIsNone(lead['last_contact_at'])

        listed = self.client.get(reverse('api_list_leads'))
        self.assertEqual(listed.status_code, 200)
        listed_lead = next(item for item in listed.json()['leads'] if item['id'] == lead['id'])
        self.assertIsNone(listed_lead['last_contact_at'])

        updated = self._post(
            'api_update_lead_last_contact',
            {'last_contact_at': '2026-12-01'},
            lead_id=lead['id'],
        )
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json()['lead']['last_contact_at'], '2026-12-01')
        self.assertEqual(
            Lead.objects.get(pk=lead['id']).last_contact_at.isoformat(),
            '2026-12-01',
        )

        cleared = self._post(
            'api_update_lead_last_contact',
            {'last_contact_at': None},
            lead_id=lead['id'],
        )
        self.assertEqual(cleared.status_code, 200)
        self.assertIsNone(cleared.json()['lead']['last_contact_at'])
        self.assertIsNone(Lead.objects.get(pk=lead['id']).last_contact_at)

        invalid = self._post(
            'api_update_lead_last_contact',
            {'last_contact_at': '01.12.2026'},
            lead_id=lead['id'],
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertIsNone(Lead.objects.get(pk=lead['id']).last_contact_at)

    def test_import_ignores_last_contact_at(self):
        response = self._post('api_import_leads', [{
            'nazwa_placowki': 'Import bez daty',
            'last_contact_at': '2026-01-01',
        }])
        self.assertEqual(response.status_code, 200)
        inserted = response.json()['inserted']
        self.assertEqual(len(inserted), 1)
        self.assertIsNone(inserted[0]['last_contact_at'])
        self.assertIsNone(Lead.objects.get(nazwa_placowki='Import bez daty').last_contact_at)


class CrmMessageSettingsApiTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.superuser = User.objects.create_superuser(
            'crm-templates-admin',
            'crm-templates-admin@example.com',
            'secret',
        )
        self.regular = User.objects.create_user('crm-templates-user', password='secret')

    def _write(self, method, payload):
        return getattr(self.client, method)(
            reverse('api_crm_message_settings'),
            data=json.dumps(payload),
            content_type='application/json',
        )

    def test_anonymous_gets_401(self):
        listed = self.client.get(reverse('api_crm_message_settings'))
        self.assertEqual(listed.status_code, 401)
        saved = self._write('post', {'proposal_subject': 'Temat'})
        self.assertEqual(saved.status_code, 401)
        self.assertEqual(CrmMessageSettings.objects.count(), 0)

    def test_non_superuser_gets_403(self):
        self.client.force_login(self.regular)
        listed = self.client.get(reverse('api_crm_message_settings'))
        self.assertEqual(listed.status_code, 403)
        saved = self._write('post', {'proposal_subject': 'Temat'})
        self.assertEqual(saved.status_code, 403)
        self.assertEqual(CrmMessageSettings.objects.count(), 0)

    def test_superuser_saves_and_reads_single_row(self):
        self.client.force_login(self.superuser)
        first_payload = {
            'proposal_subject': 'Propozycja współpracy',
            'proposal_body': 'Dzień dobry, przesyłamy propozycję.',
            'reminder_subject': 'Przypomnienie',
            'reminder_body': 'Uprzejmie przypominamy o wiadomości.',
        }
        created = self._write('post', first_payload)
        self.assertEqual(created.status_code, 200)
        created_body = created.json()
        for field, value in first_payload.items():
            self.assertEqual(created_body[field], value)

        read = self.client.get(reverse('api_crm_message_settings'))
        self.assertEqual(read.status_code, 200)
        read_body = read.json()
        for field, value in first_payload.items():
            self.assertEqual(read_body[field], value)

        second_payload = {
            'proposal_subject': 'Nowa propozycja',
            'proposal_body': 'Zaktualizowana treść propozycji.',
            'reminder_subject': 'Nowe przypomnienie',
            'reminder_body': 'Zaktualizowana treść przypomnienia.',
        }
        updated = self._write('put', second_payload)
        self.assertEqual(updated.status_code, 200)
        updated_body = updated.json()
        for field, value in second_payload.items():
            self.assertEqual(updated_body[field], value)

        self.assertEqual(CrmMessageSettings.objects.count(), 1)
        row = CrmMessageSettings.objects.get()
        self.assertEqual(row.pk, 1)
        self.assertEqual(row.proposal_subject, 'Nowa propozycja')
        self.assertEqual(row.proposal_body, 'Zaktualizowana treść propozycji.')
        self.assertEqual(row.reminder_subject, 'Nowe przypomnienie')
        self.assertEqual(row.reminder_body, 'Zaktualizowana treść przypomnienia.')
