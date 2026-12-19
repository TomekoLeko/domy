"""API remanentów (spis z natury) dla panelu React."""

import json
from decimal import Decimal, ROUND_HALF_UP

from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from domy.decorators import require_authenticated_staff_or_superuser
from products.models import Product

from .models import StockEntry, StockInventory, StockInventoryLine, StockReduction
from .views import calculate_physical_stock_level, calculate_virtual_stock_level

UNIT_SHORT = {
    'pcs': 'szt.',
    'kg': 'kg',
    'l': 'l',
    'ml': 'ml',
}

TWOPLACES = Decimal('0.01')


def _json_error(detail, status=400):
    return JsonResponse(
        {'detail': detail},
        status=status,
        json_dumps_params={'ensure_ascii': False},
    )


def _decimal_str(value):
    if value is None:
        return None
    return str(Decimal(value).quantize(TWOPLACES))


def _product_unit(product):
    return UNIT_SHORT.get(product.volume_unit) or product.get_volume_unit_display() or 'szt.'


def inventory_products_queryset():
    """Towary magazynowe widoczne na liście produktów (w tym stan zerowy)."""
    return Product.objects.filter(
        type=Product.TYPE_ITEM,
        exclude_from_catalog=False,
    ).order_by('name', 'id')


def calculate_fifo_average_net_price(product):
    """Średnia cena netto z pozostałych fizycznych przyjęć FIFO."""
    entries = StockEntry.objects.filter(
        product=product,
        stock_type='physical',
        remaining_quantity__gt=0,
    )
    totals = entries.aggregate(
        remaining=Sum('remaining_quantity'),
    )
    remaining = totals['remaining'] or 0
    if remaining <= 0:
        return Decimal('0.00')

    total_value = Decimal('0.00')
    for entry in entries:
        total_value += Decimal(entry.remaining_quantity) * entry.net_cost
    return (total_value / Decimal(remaining)).quantize(TWOPLACES, rounding=ROUND_HALF_UP)


def _gross_from_net(net_cost, vat_rate):
    vat = vat_rate if vat_rate is not None else Decimal('23.00')
    gross = Decimal(net_cost) * (Decimal('1') + (Decimal(vat) / Decimal('100')))
    return gross.quantize(TWOPLACES, rounding=ROUND_HALF_UP)


def _line_value(line):
    return (Decimal(line.counted_quantity) * line.unit_price_net).quantize(
        TWOPLACES, rounding=ROUND_HALF_UP
    )


def _inventory_total_value(inventory):
    total = Decimal('0.00')
    for line in inventory.lines.all():
        total += _line_value(line)
    return total.quantize(TWOPLACES, rounding=ROUND_HALF_UP)


def _line_to_dict(line):
    difference = line.counted_quantity - line.snapshot_quantity
    return {
        'id': line.id,
        'product_id': line.product_id,
        'product_name': line.product_name,
        'unit': line.unit,
        'snapshot_quantity': line.snapshot_quantity,
        'virtual_snapshot_quantity': line.virtual_snapshot_quantity,
        'counted_quantity': line.counted_quantity,
        'difference': difference,
        'unit_price_net': _decimal_str(line.unit_price_net),
        'value': _decimal_str(_line_value(line)),
        'notes': line.notes or '',
    }


def _inventory_to_dict(inventory, *, include_lines=False):
    payload = {
        'id': inventory.id,
        'status': inventory.status,
        'status_display': inventory.get_status_display(),
        'created_at': inventory.created_at.isoformat() if inventory.created_at else None,
        'approved_at': inventory.approved_at.isoformat() if inventory.approved_at else None,
        'created_by_id': inventory.created_by_id,
        'approved_by_id': inventory.approved_by_id,
        'total_value': _decimal_str(_inventory_total_value(inventory)),
        'line_count': inventory.lines.count() if not include_lines else None,
    }
    if include_lines:
        lines = list(inventory.lines.all())
        payload['lines'] = [_line_to_dict(line) for line in lines]
        payload['line_count'] = len(lines)
        payload['total_value'] = _decimal_str(
            sum((_line_value(line) for line in lines), Decimal('0.00'))
        )
    return payload


def _parse_json_body(request):
    if not request.body:
        return {}, None
    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        return None, _json_error('Nieprawidłowy JSON.')
    if not isinstance(data, dict):
        return None, _json_error('Nieprawidłowy JSON.')
    return data, None


def _parse_counted_quantity(value):
    if value is None or value == '':
        return None, 'Podaj ilość policzoną.'
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None, 'Ilość policzona musi być liczbą całkowitą.'
    if parsed < 0:
        return None, 'Ilość policzona nie może być ujemna.'
    return parsed, None


def _apply_stock_delta(inventory, line, delta):
    if delta == 0:
        return

    product = line.product
    if delta > 0:
        net_cost = line.unit_price_net or Decimal('0.00')
        StockEntry.objects.create(
            product=product,
            supply_order=None,
            stock_inventory=inventory,
            quantity=delta,
            net_cost=net_cost,
            gross_cost=_gross_from_net(net_cost, product.vat),
            stock_type='physical',
        )
        return

    StockReduction.objects.create(
        product=product,
        order=None,
        stock_inventory=inventory,
        quantity=abs(delta),
        stock_type='physical',
    )


@require_GET
@require_authenticated_staff_or_superuser
def api_list_stock_inventories(request):
    inventories = StockInventory.objects.prefetch_related('lines').order_by('-created_at')
    data = [_inventory_to_dict(inventory) for inventory in inventories]
    draft = next((item for item in data if item['status'] == StockInventory.STATUS_DRAFT), None)
    return JsonResponse(
        {
            'inventories': data,
            'draft_id': draft['id'] if draft else None,
        },
        json_dumps_params={'ensure_ascii': False},
    )


@require_GET
@require_authenticated_staff_or_superuser
def api_get_stock_inventory(request, inventory_id):
    inventory = get_object_or_404(
        StockInventory.objects.prefetch_related('lines'),
        pk=inventory_id,
    )
    return JsonResponse(
        {'inventory': _inventory_to_dict(inventory, include_lines=True)},
        json_dumps_params={'ensure_ascii': False},
    )


@require_POST
@require_authenticated_staff_or_superuser
def api_start_stock_inventory(request):
    if StockInventory.objects.filter(status=StockInventory.STATUS_DRAFT).exists():
        return _json_error(
            'Istnieje już otwarty szkic remanentu. Dokończ go albo anuluj przed rozpoczęciem nowego.'
        )

    try:
        with transaction.atomic():
            inventory = StockInventory.objects.create(
                status=StockInventory.STATUS_DRAFT,
                created_by=request.user if request.user.is_authenticated else None,
            )
            lines = []
            for product in inventory_products_queryset():
                snapshot_quantity = calculate_physical_stock_level(product)
                counted_quantity = snapshot_quantity if snapshot_quantity >= 0 else 0
                lines.append(
                    StockInventoryLine(
                        inventory=inventory,
                        product=product,
                        product_name=product.name,
                        unit=_product_unit(product),
                        snapshot_quantity=snapshot_quantity,
                        virtual_snapshot_quantity=calculate_virtual_stock_level(product),
                        counted_quantity=counted_quantity,
                        unit_price_net=calculate_fifo_average_net_price(product),
                    )
                )
            StockInventoryLine.objects.bulk_create(lines)
    except IntegrityError:
        return _json_error(
            'Istnieje już otwarty szkic remanentu. Dokończ go albo anuluj przed rozpoczęciem nowego.'
        )

    inventory = StockInventory.objects.prefetch_related('lines').get(pk=inventory.pk)
    return JsonResponse(
        {'status': 'success', 'inventory': _inventory_to_dict(inventory, include_lines=True)},
        json_dumps_params={'ensure_ascii': False},
    )


@require_POST
@require_authenticated_staff_or_superuser
def api_update_stock_inventory(request, inventory_id):
    inventory = get_object_or_404(StockInventory, pk=inventory_id)
    if inventory.status != StockInventory.STATUS_DRAFT:
        return _json_error('Zatwierdzony remanent nie może być edytowany.')

    data, err = _parse_json_body(request)
    if err:
        return err

    raw_lines = data.get('lines')
    if not isinstance(raw_lines, list):
        return _json_error('Pole lines musi być listą.')

    lines_by_id = {line.id: line for line in inventory.lines.all()}
    updates = []
    field_errors = {}

    for raw_line in raw_lines:
        if not isinstance(raw_line, dict):
            return _json_error('Nieprawidłowa pozycja remanentu.')
        try:
            line_id = int(raw_line.get('id'))
        except (TypeError, ValueError):
            return _json_error('Nieprawidłowy identyfikator pozycji remanentu.')
        line = lines_by_id.get(line_id)
        if line is None:
            return _json_error('Nie znaleziono pozycji remanentu.')

        counted, counted_error = _parse_counted_quantity(raw_line.get('counted_quantity'))
        notes = raw_line.get('notes', line.notes)
        if notes is None:
            notes = ''
        notes = str(notes)
        if len(notes) > 255:
            field_errors[str(line_id)] = 'Uwagi mogą mieć maksymalnie 255 znaków.'
        if counted_error:
            field_errors[str(line_id)] = counted_error
            continue
        updates.append((line, counted, notes))

    if field_errors:
        return JsonResponse(
            {
                'detail': 'Popraw błędy w pozycjach remanentu.',
                'field_errors': field_errors,
            },
            status=400,
            json_dumps_params={'ensure_ascii': False},
        )

    with transaction.atomic():
        locked = StockInventory.objects.select_for_update().get(pk=inventory.pk)
        if locked.status != StockInventory.STATUS_DRAFT:
            return _json_error('Zatwierdzony remanent nie może być edytowany.')
        for line, counted, notes in updates:
            line.counted_quantity = counted
            line.notes = notes
            line.save(update_fields=['counted_quantity', 'notes'])

    inventory = StockInventory.objects.prefetch_related('lines').get(pk=inventory.pk)
    return JsonResponse(
        {'status': 'success', 'inventory': _inventory_to_dict(inventory, include_lines=True)},
        json_dumps_params={'ensure_ascii': False},
    )


@require_POST
@require_authenticated_staff_or_superuser
def api_approve_stock_inventory(request, inventory_id):
    inventory = get_object_or_404(StockInventory, pk=inventory_id)
    if inventory.status != StockInventory.STATUS_DRAFT:
        return _json_error('Ten remanent jest już zatwierdzony.')

    data, err = _parse_json_body(request)
    if err:
        return err

    with transaction.atomic():
        locked = (
            StockInventory.objects.select_for_update()
            .prefetch_related('lines__product')
            .get(pk=inventory.pk)
        )
        if locked.status != StockInventory.STATUS_DRAFT:
            return _json_error('Ten remanent jest już zatwierdzony.')

        raw_lines = data.get('lines')
        if raw_lines is not None:
            if not isinstance(raw_lines, list):
                return _json_error('Pole lines musi być listą.')
            lines_by_id = {line.id: line for line in locked.lines.all()}
            field_errors = {}
            pending_updates = []
            for raw_line in raw_lines:
                if not isinstance(raw_line, dict):
                    return _json_error('Nieprawidłowa pozycja remanentu.')
                try:
                    line_id = int(raw_line.get('id'))
                except (TypeError, ValueError):
                    return _json_error('Nieprawidłowy identyfikator pozycji remanentu.')
                line = lines_by_id.get(line_id)
                if line is None:
                    return _json_error('Nie znaleziono pozycji remanentu.')
                counted, counted_error = _parse_counted_quantity(raw_line.get('counted_quantity'))
                notes = raw_line.get('notes', line.notes)
                if notes is None:
                    notes = ''
                notes = str(notes)
                if len(notes) > 255:
                    field_errors[str(line_id)] = 'Uwagi mogą mieć maksymalnie 255 znaków.'
                if counted_error:
                    field_errors[str(line_id)] = counted_error
                    continue
                pending_updates.append((line, counted, notes))
            if field_errors:
                return JsonResponse(
                    {
                        'detail': 'Popraw błędy w pozycjach remanentu.',
                        'field_errors': field_errors,
                    },
                    status=400,
                    json_dumps_params={'ensure_ascii': False},
                )
            for line, counted, notes in pending_updates:
                line.counted_quantity = counted
                line.notes = notes
                line.save(update_fields=['counted_quantity', 'notes'])

        for line in locked.lines.select_related('product'):
            delta = line.counted_quantity - line.snapshot_quantity
            stock_before = calculate_physical_stock_level(line.product)
            _apply_stock_delta(locked, line, delta)
            stock_after = calculate_physical_stock_level(line.product)
            if stock_after != stock_before + delta:
                raise RuntimeError(
                    f'Korekta stanu dla produktu {line.product_id} nie zgadza się z różnicą remanentu.'
                )

        locked.status = StockInventory.STATUS_APPROVED
        locked.approved_at = timezone.now()
        locked.approved_by = request.user if request.user.is_authenticated else None
        locked.save(update_fields=['status', 'approved_at', 'approved_by'])

    inventory = StockInventory.objects.prefetch_related('lines').get(pk=inventory.pk)
    return JsonResponse(
        {'status': 'success', 'inventory': _inventory_to_dict(inventory, include_lines=True)},
        json_dumps_params={'ensure_ascii': False},
    )


@require_POST
@require_authenticated_staff_or_superuser
def api_cancel_stock_inventory(request, inventory_id):
    inventory = get_object_or_404(StockInventory, pk=inventory_id)
    if inventory.status != StockInventory.STATUS_DRAFT:
        return _json_error('Można anulować tylko szkic remanentu.')

    with transaction.atomic():
        locked = StockInventory.objects.select_for_update().get(pk=inventory.pk)
        if locked.status != StockInventory.STATUS_DRAFT:
            return _json_error('Można anulować tylko szkic remanentu.')
        deleted_id = locked.id
        locked.delete()

    return JsonResponse(
        {'status': 'success', 'inventory_id': deleted_id},
        json_dumps_params={'ensure_ascii': False},
    )


@require_POST
@require_authenticated_staff_or_superuser
def api_delete_stock_inventory(request, inventory_id):
    """Usuwa szkic albo zatwierdzony remanent bez zmiany stanu magazynu."""
    inventory = get_object_or_404(StockInventory, pk=inventory_id)

    with transaction.atomic():
        locked = StockInventory.objects.select_for_update().get(pk=inventory.pk)
        deleted_id = locked.id
        if locked.status == StockInventory.STATUS_APPROVED:
            # PROTECT na FK: odpinamy korekty, żeby nie ruszać żywego stanu.
            StockEntry.objects.filter(stock_inventory=locked).update(stock_inventory=None)
            StockReduction.objects.filter(stock_inventory=locked).update(stock_inventory=None)
        locked.delete()

    return JsonResponse(
        {'status': 'success', 'inventory_id': deleted_id},
        json_dumps_params={'ensure_ascii': False},
    )
