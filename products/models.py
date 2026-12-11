from django.db import models
from django.contrib.auth import get_user_model
from django.conf import settings
from django.utils import timezone
from decimal import Decimal
from .category_icons import DEFAULT_CATEGORY_ICON


def payment_amount_attributed_to_order_item(payment, order_item):
    """
    Legacy: kwota z płatności przypisana do pozycji proporcjonalnie do `price` względem
    sumy cen pozycji powiązanych M2M — używane tylko gdy brak wiersza
    `SettlementAllocation` dla tej pary (płatność, pozycja).
    """
    linked = list(payment.related_order_items.all())
    ids = {x.id for x in linked}
    if order_item.id not in ids:
        return Decimal('0')
    denom = sum((x.price for x in linked), start=Decimal('0'))
    if denom <= 0:
        return Decimal('0')
    return payment.amount * order_item.price / denom


class ProductCategory(models.Model):
    name = models.CharField(max_length=50, unique=True)
    icon = models.CharField(max_length=50, default=DEFAULT_CATEGORY_ICON)

    def __str__(self):
        return self.name

    class Meta:
        verbose_name = "Kategoria produktu"
        verbose_name_plural = "Kategorie produktów"

class Product(models.Model):
    TYPE_ITEM = 'item'
    TYPE_SHIPMENT = 'shipment'
    TYPE_SERVICE = 'service'

    TYPE_CHOICES = [
        (TYPE_ITEM, 'Towar'),
        (TYPE_SHIPMENT, 'Wysyłka'),
        (TYPE_SERVICE, 'Usługa'),
    ]

    UNIT_CHOICES = [
        ("l", "Litry"),
        ("ml", "Mililitry"),
        ("kg", "Kilogramy"),
        ("pcs", "Sztuki"),
    ]

    name = models.CharField(max_length=200)
    description = models.TextField(blank=True, null=True)
    is_active = models.BooleanField(default=True)
    is_gratis = models.BooleanField(
        default=False,
        verbose_name='Gratis',
        help_text='Każda sztuka w nowym zamówieniu ma cenę rozliczenia 0. Cena katalogowa zostaje w wartości zamówienia.',
    )
    type = models.CharField(
        max_length=20,
        choices=TYPE_CHOICES,
        default=TYPE_ITEM,
        verbose_name='Typ',
    )
    exclude_from_catalog = models.BooleanField(
        default=False,
        verbose_name='Ukryj w katalogu sklepu',
    )
    categories = models.ManyToManyField(ProductCategory, related_name='products', blank=True)
    vat = models.DecimalField(max_digits=4, decimal_places=2, default=23.00)
    ean = models.CharField(max_length=13, blank=True, null=True)
    volume_value = models.DecimalField(
        max_digits=10, 
        decimal_places=2,
        default=1.00
    )
    volume_unit = models.CharField(
        max_length=10, 
        choices=UNIT_CHOICES,
        default='pcs'
    )

    def __str__(self):
        return self.name

class ProductImage(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="images")
    image = models.ImageField(upload_to='', blank=True, null=True)
    caption = models.CharField(max_length=255, blank=True, null=True)

    def __str__(self):
        return f"Image for {self.product.name}"

class PriceList(models.Model):
    name = models.CharField(max_length=255)
    is_standard = models.BooleanField(default=False)

    def save(self, *args, **kwargs):
        # If this price list is being set as standard, unset any other standard price list
        if self.is_standard:
            PriceList.objects.filter(is_standard=True).update(is_standard=False)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name

class Price(models.Model):
    price_list = models.ForeignKey(PriceList, on_delete=models.CASCADE, related_name='prices')
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='prices')
    net_price = models.DecimalField(max_digits=10, decimal_places=2)
    gross_price = models.DecimalField(max_digits=10, decimal_places=2)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['price_list', 'product'], name='unique_price_per_product_per_list')
        ]

    def __str__(self):
        return f"{self.product.name} ({self.price_list.name}) - Net: {self.net_price}, Gross: {self.gross_price}"

class Cart(models.Model):
    user = models.ForeignKey(get_user_model(), on_delete=models.CASCADE)
    buyer = models.ForeignKey(get_user_model(), on_delete=models.CASCADE, related_name='shopping_carts')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Cart for {self.buyer.profile.name or self.buyer.username}"

    @property
    def total_cost(self):
        return sum(item.subtotal for item in self.items.all())

    @property
    def payable_merchandise_total(self):
        """Suma katalogowa pozycji, które kupujący może opłacić. Gratis nie wchodzi."""
        total = Decimal('0.00')
        for item in self.items.all():
            if item.product.is_gratis:
                continue
            total += item.subtotal
        return total

    @property
    def total_items(self):
        return self.items.count()

class CartItem(models.Model):
    cart = models.ForeignKey(Cart, related_name='items', on_delete=models.CASCADE)
    product = models.ForeignKey('Product', on_delete=models.CASCADE)
    quantity = models.PositiveIntegerField(default=1)
    price = models.DecimalField(max_digits=10, decimal_places=2)  # Store the price at the time of adding to cart
    is_gratis = models.BooleanField(default=False)
    buyer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_cart_items',
        verbose_name="Przypisany odbiorca"
    )

    @property
    def subtotal(self):
        return self.quantity * self.price

class Order(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Oczekujące'),
        ('accepted', 'Przyjęte'),
        ('shipped', 'Nadane'),
        ('delivered', 'Dostarczone'),
        ('cancelled', 'Anulowane'),
    ]

    PAYMENT_STATUS_CHOICES = [
        ('pending', 'Oczekująca'),
        ('processing', 'W trakcie rozliczenia'),
        ('partial', 'Częściowo opłacone'),
        ('paid', 'Opłacone'),
        ('rejected', 'Odrzucone'),
        ('cancelled', 'Rozliczenie anulowane'),
    ]

    user = models.ForeignKey(get_user_model(), on_delete=models.CASCADE)
    buyer = models.ForeignKey(get_user_model(), on_delete=models.CASCADE, related_name='buyer_orders')
    status = models.CharField(
        max_length=20, 
        choices=STATUS_CHOICES, 
        default='pending'
    )
    payment_status = models.CharField(
        max_length=20,
        choices=PAYMENT_STATUS_CHOICES,
        default='pending',
        verbose_name='Status rozliczenia',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    order_number = models.CharField(max_length=20, unique=True, null=True, blank=True)
    total_cost = models.DecimalField(max_digits=10, decimal_places=2)
    max_payable_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)

    def save(self, *args, **kwargs):
        if not self.order_number:
            now = timezone.now()
            month = now.month
            year = now.year

            last_order = (
                Order.objects.filter(
                    created_at__month=month,
                    created_at__year=year,
                    order_number__isnull=False,
                )
                .exclude(order_number='')
                .order_by('-id')
                .first()
            )

            if last_order and last_order.order_number:
                try:
                    last_number = int(last_order.order_number.split('/')[0])
                    new_number = str(last_number + 1).zfill(2)
                except (ValueError, IndexError):
                    new_number = '01'
            else:
                new_number = '01'

            self.order_number = f"{new_number}/{str(month).zfill(2)}/{year}"

        super().save(*args, **kwargs)

    def __str__(self):
        label = self.order_number or self.id
        return f"Order {label} by {self.buyer.profile.name or self.buyer.username}"

    def update_payment_status_from_settlement(self):
        """
        Ustawia payment_status na podstawie rozliczenia pozycji kupującego (`buyer_id == order.buyer_id`).

        Sumuje `OrderItem.left_to_pay` i `price` — `left_to_pay` liczy się z `SettlementAllocation`
        oraz przejściowo z podziału proporcjonalnego M2M tam, gdzie brak wiersza alokacji.

        Nie nadpisuje stanów końcowych ustawianych ręcznie: rejected, cancelled.
        """
        if self.payment_status in ('rejected', 'cancelled'):
            return

        items = list(self.iter_buyer_payable_items())
        if not items:
            return

        total_left = sum((item.left_to_pay for item in items), start=Decimal('0'))
        total_price = sum((item.price for item in items), start=Decimal('0'))
        paid_amount = total_price - total_left

        if total_left <= Decimal('0.01'):
            new_status = 'paid'
        elif paid_amount > Decimal('0.01'):
            new_status = 'partial'
        else:
            new_status = 'pending'

        if self.payment_status != new_status:
            self.payment_status = new_status
            self.save(update_fields=['payment_status'])

    def iter_buyer_payable_items(self):
        """
        Pozycje, które kupujący zamówienia może realnie opłacić.

        Gratis (cena rozliczenia 0, bez płatnika) nie wchodzi do sum „do zapłaty”,
        statusu płatności ani podziału wpłaty.
        """
        buyer_id = self.buyer_id
        for item in self.items.all():
            if item.is_gratis:
                continue
            if item.buyer_id == buyer_id:
                yield item

class OrderItem(models.Model):
    order = models.ForeignKey(Order, related_name='items', on_delete=models.CASCADE)
    product = models.ForeignKey('Product', on_delete=models.CASCADE)
    price = models.DecimalField(max_digits=10, decimal_places=2)  # Cena rozliczenia w momencie zamówienia
    catalog_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        verbose_name='Cena katalogowa',
    )
    is_gratis = models.BooleanField(default=False)
    buyer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_order_items',
        verbose_name="Przypisany odbiorca"
    )
    shipment = models.ForeignKey(
        'shipping.Shipment',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='items',
        verbose_name='Wysyłka',
    )

    @property
    def sum_of_order_item_payments(self):
        """
        Rozliczona kwota na pozycji: suma `SettlementAllocation.allocated_amount` dla tej pozycji,
        plus dla każdej płatności powiązanej M2M bez wiersza alokacji — `payment_amount_attributed_to_order_item`.
        Alokacje bez M2M (sieroty) wchodzą wyłącznie w pierwszej sumie.
        """
        allocations = list(self.settlement_allocations.all())
        total = sum((a.allocated_amount for a in allocations), start=Decimal('0'))
        payment_ids_with_allocation = {a.payment_id for a in allocations}

        if 'payments' in getattr(self, '_prefetched_objects_cache', {}):
            payments_iter = self.payments.all()
        else:
            payments_iter = self.payments.prefetch_related(
                'related_order_items',
                'settlement_allocations',
            ).all()

        for p in payments_iter:
            if p.id not in payment_ids_with_allocation:
                total += payment_amount_attributed_to_order_item(p, self)

        return total

    @property
    def left_to_pay(self):
        raw = self.price - self.sum_of_order_item_payments
        if raw <= Decimal('0.01'):
            return Decimal('0.00')
        return raw.quantize(Decimal('0.01'))

