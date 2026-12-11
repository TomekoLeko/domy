from django.db import models


class Lead(models.Model):
    """Placówka z importu CRM. Status „Klient” nie tworzy użytkownika ani zamówienia."""

    class Status(models.TextChoices):
        NEW = 'new', 'Nowy'
        PROPOSAL_SENT = 'proposal_sent', 'Wysłano propozycję'
        CONTACT_REPEATED = 'contact_repeated', 'Ponowiono kontakt'
        IN_TALKS = 'in_talks', 'W trakcie rozmów'
        CONTACT_LATER = 'contact_later', 'Do kontaktu później'
        CLIENT = 'client', 'Klient'
        NO_RESPONSE = 'no_response', 'Brak odpowiedzi'
        LOST = 'lost', 'Stracony'

    id_placowki = models.BigIntegerField(
        'ID placówki',
        null=True,
        blank=True,
        unique=True,
    )
    nazwa_placowki = models.TextField('Nazwa placówki', null=True, blank=True)
    typ_pieczy_zastepczej = models.TextField('Typ pieczy zastępczej', null=True, blank=True)
    wojewodztwo = models.TextField('Województwo', null=True, blank=True)
    miejscowosc = models.TextField('Miejscowość', null=True, blank=True)
    kod_pocztowy = models.TextField('Kod pocztowy', null=True, blank=True)
    ulica = models.TextField('Ulica', null=True, blank=True)
    osoba_prowadzaca = models.TextField('Osoba prowadząca', null=True, blank=True)
    telefon = models.TextField('Telefon', null=True, blank=True)
    email = models.TextField('Email', null=True, blank=True)
    # Tekst, żeby zagnieżdżona wartość z importu zapisała się jako JSON i dała się odczytać z powrotem.
    liczba_dzieci = models.TextField('Liczba dzieci', null=True, blank=True)
    wiek_dzieci = models.TextField('Wiek dzieci', null=True, blank=True)
    opis_placowki = models.TextField('Opis placówki', null=True, blank=True)
    url_placowki = models.TextField('URL placówki', null=True, blank=True)
    status = models.CharField(
        'Status',
        max_length=32,
        choices=Status.choices,
        default=Status.NEW,
    )
    last_contact_at = models.DateField('Data ostatniego kontaktu', null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['nazwa_placowki', 'id']
        verbose_name = 'Lead'
        verbose_name_plural = 'Leady'

    def __str__(self):
        return self.nazwa_placowki or f'Lead #{self.pk}'


class CrmMessageSettings(models.Model):
    """Jedna kopia szablonów maili CRM, wspólna dla całego systemu."""

    SINGLETON_PK = 1

    proposal_subject = models.CharField(
        'Tytuł maila z propozycją',
        max_length=200,
        blank=True,
        default='',
    )
    proposal_body = models.TextField(
        'Treść maila z propozycją',
        blank=True,
        default='',
    )
    reminder_subject = models.CharField(
        'Tytuł maila z przypomnieniem',
        max_length=200,
        blank=True,
        default='',
    )
    reminder_body = models.TextField(
        'Treść maila z przypomnieniem',
        blank=True,
        default='',
    )

    class Meta:
        verbose_name = 'Szablony wiadomości CRM'
        verbose_name_plural = 'Szablony wiadomości CRM'

    def save(self, *args, **kwargs):
        self.pk = self.SINGLETON_PK
        self._state.adding = not type(self).objects.filter(pk=self.SINGLETON_PK).exists()
        super().save(*args, **kwargs)

    @classmethod
    def get_solo(cls):
        obj, _created = cls.objects.get_or_create(pk=cls.SINGLETON_PK)
        return obj

    def __str__(self):
        return 'Szablony wiadomości CRM'
