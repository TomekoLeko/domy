"""Pozycja wysyłki dopinana automatycznie do każdego zamówienia."""

from decimal import Decimal

from .models import Order, OrderItem, Product

ORDER_SHIPMENT_THRESHOLD = Decimal('200.00')
ORDER_SHIPMENT_PRICE_BELOW_THRESHOLD = Decimal('15.00')
ORDER_SHIPMENT_PRICE_AT_OR_ABOVE_THRESHOLD = Decimal('0.00')


def payable_merchandise_total_from_order_items(order):
    """
    Suma cen rozliczenia towaru bez pozycji gratis i bez wysyłki.

    Próg darmowej wysyłki i rabat liczą się od tej kwoty. Wartość katalogowa gratis
    siedzi w `Order.total_cost`, nie tutaj.
    """
    total = Decimal('0.00')
    for item in order.items.select_related('product').all():
        if item.is_gratis:
            continue
        if item.product.type == Product.TYPE_SHIPMENT:
            continue
        total += item.price
    return total


def create_order_items_from_cart(order, cart):
    """Jedna pozycja zamówienia na sztukę. Gratis: cena rozliczenia 0, katalog z koszyka, bez płatnika."""
    created = []
    for cart_item in cart.items.select_related('product').all():
        is_gratis = bool(cart_item.product.is_gratis)
        catalog_price = cart_item.price
        settlement_price = Decimal('0.00') if is_gratis else catalog_price
        for _ in range(cart_item.quantity):
            created.append(
                OrderItem.objects.create(
                    order=order,
                    product=cart_item.product,
                    price=settlement_price,
                    catalog_price=catalog_price,
                    is_gratis=is_gratis,
                )
            )
    return created


def append_shipment_order_item(order):
    """
    Dopina pierwszy aktywny produkt typu wysyłka (`type=shipment`) do zamówienia.

    Cena brutto: 15 zł gdy wartość towaru płatnego (bez gratis) < 200 zł,
    w przeciwnym razie 0 zł. Samo zamówienie gratis jest poniżej progu.

    Aktualizuje `total_cost` i `max_payable_amount` (jeśli ustawione). Nie tworzy redukcji magazynowej.
    Zwraca utworzony OrderItem lub None, gdy brak aktywnego produktu wysyłki.
    """
    merchandise_total = payable_merchandise_total_from_order_items(order)
    if merchandise_total >= ORDER_SHIPMENT_THRESHOLD:
        shipment_price = ORDER_SHIPMENT_PRICE_AT_OR_ABOVE_THRESHOLD
    else:
        shipment_price = ORDER_SHIPMENT_PRICE_BELOW_THRESHOLD

    service_product = (
        Product.objects.filter(type=Product.TYPE_SHIPMENT, is_active=True).order_by('pk').first()
    )
    if service_product is None:
        return None

    item = OrderItem.objects.create(
        order=order,
        product=service_product,
        price=shipment_price,
        catalog_price=shipment_price,
        is_gratis=False,
        buyer_id=order.buyer_id,
    )

    order.total_cost = order.total_cost + shipment_price
    update_fields = ['total_cost']
    if order.max_payable_amount is not None:
        order.max_payable_amount = order.max_payable_amount + shipment_price
        update_fields.append('max_payable_amount')
    order.save(update_fields=update_fields)

    return item


# Zachowana nazwa dla istniejących importów.
maybe_append_low_order_service_item = append_shipment_order_item
