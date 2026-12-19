import json
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from products.models import Order, Product
from stock.inventory_api import calculate_fifo_average_net_price
from stock.models import StockEntry, StockInventory, StockReduction, Supplier, SupplyOrder
from stock.views import calculate_physical_stock_level


class StockInventoryApiTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.staff = User.objects.create_user('staff', password='secret', is_staff=True)
        self.superuser = User.objects.create_superuser('admin', password='secret')
        self.buyer = User.objects.create_user('buyer', password='secret')

        self.supplier = Supplier.objects.create(
            name='Hurtownia',
            address='Testowa 1',
            postal='00-001',
            city='Warszawa',
            mail='hurt@example.com',
            phone='123456789',
            nip='1234567890',
        )
        self.product = Product.objects.create(
            name='Mąka',
            type=Product.TYPE_ITEM,
            volume_unit='pcs',
            vat=Decimal('23.00'),
        )
        self.zero_product = Product.objects.create(
            name='Cukier',
            type=Product.TYPE_ITEM,
            volume_unit='kg',
        )
        self.service = Product.objects.create(
            name='Pakowanie',
            type=Product.TYPE_SERVICE,
        )
        self.hidden = Product.objects.create(
            name='Ukryty towar',
            type=Product.TYPE_ITEM,
            exclude_from_catalog=True,
        )

        self._add_physical_stock(self.product, quantity=10, remaining=6, net_cost=Decimal('4.00'))
        self._add_physical_stock(self.product, quantity=4, remaining=4, net_cost=Decimal('6.00'))
        # Physical stock = 14 - 4 issued from first entries via remaining, but
        # calculate_physical_stock_level uses entry qty minus reductions.
        # Create reductions so physical stock is 10: entries 14, reductions 4.
        order = Order.objects.create(
            user=self.buyer,
            buyer=self.buyer,
            total_cost=Decimal('0.00'),
        )
        first_entry = StockEntry.objects.filter(product=self.product).order_by('id').first()
        StockReduction.objects.create(
            product=self.product,
            order=order,
            quantity=4,
            stock_type='physical',
            stock_entry=first_entry,
        )
        first_entry.remaining_quantity = 6
        first_entry.save(update_fields=['remaining_quantity'])

    def _add_physical_stock(self, product, quantity, remaining, net_cost):
        supply_order = SupplyOrder.objects.create(supplier=self.supplier)
        entry = StockEntry.objects.create(
            product=product,
            supply_order=supply_order,
            quantity=quantity,
            net_cost=net_cost,
            gross_cost=(net_cost * Decimal('1.23')).quantize(Decimal('0.01')),
            stock_type='physical',
        )
        if remaining != quantity:
            entry.remaining_quantity = remaining
            entry.save(update_fields=['remaining_quantity'])
        return entry

    def _login_staff(self):
        self.client.force_login(self.staff)

    def _post_json(self, name, payload=None, args=None):
        return self.client.post(
            reverse(name, args=args or []),
            data=json.dumps(payload or {}),
            content_type='application/json',
        )

    def test_unauthenticated_and_non_staff_are_denied(self):
        response = self.client.get(reverse('api_list_stock_inventories'))
        self.assertIn(response.status_code, (302, 401, 403))

        self.client.force_login(self.buyer)
        response = self.client.get(reverse('api_list_stock_inventories'))
        self.assertNotEqual(response.get('Content-Type', ''), 'application/json')
        self.assertFalse(
            response.status_code == 200 and b'"inventories"' in response.content
        )

        response = self._post_json('api_start_stock_inventory')
        self.assertFalse(StockInventory.objects.exists())
        self.assertFalse(
            response.status_code == 200 and b'"inventory"' in response.content
        )

    def test_start_snapshot_stores_physical_qty_and_fifo_net_price(self):
        self._login_staff()
        expected_price = calculate_fifo_average_net_price(self.product)
        # remaining 6 * 4.00 + 4 * 6.00 = 48; remaining qty 10; average 4.80
        self.assertEqual(expected_price, Decimal('4.80'))
        self.assertEqual(calculate_physical_stock_level(self.product), 10)

        response = self._post_json('api_start_stock_inventory')
        self.assertEqual(response.status_code, 200)
        inventory = response.json()['inventory']
        self.assertEqual(inventory['status'], 'draft')

        lines = {line['product_id']: line for line in inventory['lines']}
        self.assertIn(self.product.id, lines)
        self.assertIn(self.zero_product.id, lines)
        self.assertNotIn(self.service.id, lines)
        self.assertNotIn(self.hidden.id, lines)

        flour = lines[self.product.id]
        self.assertEqual(flour['snapshot_quantity'], 10)
        self.assertEqual(flour['counted_quantity'], 10)
        self.assertEqual(flour['unit_price_net'], '4.80')
        self.assertEqual(flour['unit'], 'szt.')

        sugar = lines[self.zero_product.id]
        self.assertEqual(sugar['snapshot_quantity'], 0)
        self.assertEqual(sugar['unit_price_net'], '0.00')
        self.assertEqual(sugar['unit'], 'kg')

    def test_only_one_draft_is_allowed(self):
        self._login_staff()
        first = self._post_json('api_start_stock_inventory')
        self.assertEqual(first.status_code, 200)

        second = self._post_json('api_start_stock_inventory')
        self.assertEqual(second.status_code, 400)
        self.assertIn('szkic', second.json()['detail'].lower())
        self.assertEqual(StockInventory.objects.filter(status='draft').count(), 1)

    def test_draft_update_changes_counted_quantity_and_notes(self):
        self._login_staff()
        start = self._post_json('api_start_stock_inventory')
        inventory = start.json()['inventory']
        line = next(item for item in inventory['lines'] if item['product_id'] == self.product.id)

        response = self._post_json(
            'api_update_stock_inventory',
            {
                'lines': [
                    {
                        'id': line['id'],
                        'counted_quantity': 8,
                        'notes': 'Brak dwóch sztuk',
                    }
                ]
            },
            args=[inventory['id']],
        )
        self.assertEqual(response.status_code, 200)
        updated = next(
            item
            for item in response.json()['inventory']['lines']
            if item['id'] == line['id']
        )
        self.assertEqual(updated['counted_quantity'], 8)
        self.assertEqual(updated['difference'], -2)
        self.assertEqual(updated['notes'], 'Brak dwóch sztuk')
        self.assertEqual(calculate_physical_stock_level(self.product), 10)

    def test_approve_applies_delta_after_later_stock_movement(self):
        self._login_staff()
        start = self._post_json('api_start_stock_inventory')
        inventory = start.json()['inventory']
        flour_line = next(item for item in inventory['lines'] if item['product_id'] == self.product.id)
        sugar_line = next(item for item in inventory['lines'] if item['product_id'] == self.zero_product.id)

        self._post_json(
            'api_update_stock_inventory',
            {
                'lines': [
                    {'id': flour_line['id'], 'counted_quantity': 8, 'notes': ''},
                    {'id': sugar_line['id'], 'counted_quantity': 3, 'notes': 'Znaleziono zapas'},
                ]
            },
            args=[inventory['id']],
        )

        # Delivery after snapshot: live stock must keep this movement.
        self._add_physical_stock(self.product, quantity=5, remaining=5, net_cost=Decimal('7.00'))
        self.assertEqual(calculate_physical_stock_level(self.product), 15)

        stock_before_approve = calculate_physical_stock_level(self.product)
        response = self._post_json('api_approve_stock_inventory', {}, args=[inventory['id']])
        self.assertEqual(response.status_code, 200)
        approved = response.json()['inventory']
        self.assertEqual(approved['status'], 'approved')

        # counted 8 - snapshot 10 = -2; 15 - 2 = 13
        self.assertEqual(calculate_physical_stock_level(self.product), stock_before_approve - 2)
        self.assertEqual(calculate_physical_stock_level(self.product), 13)
        self.assertEqual(calculate_physical_stock_level(self.zero_product), 3)

        flour_reduction = StockReduction.objects.filter(
            stock_inventory_id=inventory['id'],
            product=self.product,
        )
        self.assertTrue(flour_reduction.exists())
        self.assertIsNone(flour_reduction.first().order_id)

        sugar_entry = StockEntry.objects.get(
            stock_inventory_id=inventory['id'],
            product=self.zero_product,
        )
        self.assertEqual(sugar_entry.quantity, 3)
        self.assertEqual(sugar_entry.net_cost, Decimal('0.00'))
        self.assertIsNone(sugar_entry.supply_order_id)
        self.assertEqual(sugar_entry.remaining_quantity, 3)

        approved_flour = next(
            item for item in approved['lines'] if item['product_id'] == self.product.id
        )
        self.assertEqual(approved_flour['unit_price_net'], '4.80')
        self.assertEqual(approved_flour['counted_quantity'], 8)
        self.assertEqual(approved_flour['value'], '38.40')

    def test_approved_remanent_cannot_be_edited(self):
        self._login_staff()
        start = self._post_json('api_start_stock_inventory')
        inventory_id = start.json()['inventory']['id']
        approve = self._post_json('api_approve_stock_inventory', {}, args=[inventory_id])
        self.assertEqual(approve.status_code, 200)

        line_id = approve.json()['inventory']['lines'][0]['id']
        update = self._post_json(
            'api_update_stock_inventory',
            {'lines': [{'id': line_id, 'counted_quantity': 1, 'notes': 'x'}]},
            args=[inventory_id],
        )
        self.assertEqual(update.status_code, 400)
        self.assertIn('zatwierdzony', update.json()['detail'].lower())

        cancel = self._post_json('api_cancel_stock_inventory', {}, args=[inventory_id])
        self.assertEqual(cancel.status_code, 400)
        self.assertTrue(StockInventory.objects.filter(pk=inventory_id, status='approved').exists())

    def test_cancel_draft_does_not_change_stock(self):
        self._login_staff()
        start = self._post_json('api_start_stock_inventory')
        inventory = start.json()['inventory']
        line = next(item for item in inventory['lines'] if item['product_id'] == self.product.id)
        self._post_json(
            'api_update_stock_inventory',
            {'lines': [{'id': line['id'], 'counted_quantity': 1, 'notes': ''}]},
            args=[inventory['id']],
        )

        stock_before = calculate_physical_stock_level(self.product)
        response = self._post_json('api_cancel_stock_inventory', {}, args=[inventory['id']])
        self.assertEqual(response.status_code, 200)
        self.assertFalse(StockInventory.objects.filter(pk=inventory['id']).exists())
        self.assertEqual(calculate_physical_stock_level(self.product), stock_before)
        self.assertFalse(StockReduction.objects.filter(stock_inventory_id=inventory['id']).exists())
        self.assertFalse(StockEntry.objects.filter(stock_inventory_id=inventory['id']).exists())

    def test_surplus_uses_snapshot_unit_price(self):
        self._login_staff()
        start = self._post_json('api_start_stock_inventory')
        inventory = start.json()['inventory']
        line = next(item for item in inventory['lines'] if item['product_id'] == self.product.id)
        self._post_json(
            'api_approve_stock_inventory',
            {'lines': [{'id': line['id'], 'counted_quantity': 12, 'notes': ''}]},
            args=[inventory['id']],
        )
        entry = StockEntry.objects.get(stock_inventory_id=inventory['id'], product=self.product)
        self.assertEqual(entry.quantity, 2)
        self.assertEqual(entry.net_cost, Decimal('4.80'))
        self.assertEqual(calculate_physical_stock_level(self.product), 12)

    def test_delete_draft_does_not_change_stock(self):
        self._login_staff()
        start = self._post_json('api_start_stock_inventory')
        inventory = start.json()['inventory']
        line = next(item for item in inventory['lines'] if item['product_id'] == self.product.id)
        self._post_json(
            'api_update_stock_inventory',
            {'lines': [{'id': line['id'], 'counted_quantity': 1, 'notes': ''}]},
            args=[inventory['id']],
        )

        stock_before = calculate_physical_stock_level(self.product)
        response = self._post_json('api_delete_stock_inventory', {}, args=[inventory['id']])
        self.assertEqual(response.status_code, 200)
        self.assertFalse(StockInventory.objects.filter(pk=inventory['id']).exists())
        self.assertEqual(calculate_physical_stock_level(self.product), stock_before)
        self.assertFalse(StockReduction.objects.filter(stock_inventory_id=inventory['id']).exists())
        self.assertFalse(StockEntry.objects.filter(stock_inventory_id=inventory['id']).exists())

    def test_delete_approved_keeps_stock_and_detaches_movements(self):
        self._login_staff()
        start = self._post_json('api_start_stock_inventory')
        inventory = start.json()['inventory']
        flour_line = next(item for item in inventory['lines'] if item['product_id'] == self.product.id)
        sugar_line = next(item for item in inventory['lines'] if item['product_id'] == self.zero_product.id)
        approve = self._post_json(
            'api_approve_stock_inventory',
            {
                'lines': [
                    {'id': flour_line['id'], 'counted_quantity': 8, 'notes': ''},
                    {'id': sugar_line['id'], 'counted_quantity': 3, 'notes': ''},
                ]
            },
            args=[inventory['id']],
        )
        self.assertEqual(approve.status_code, 200)

        flour_stock_before = calculate_physical_stock_level(self.product)
        sugar_stock_before = calculate_physical_stock_level(self.zero_product)
        flour_reduction = StockReduction.objects.get(
            stock_inventory_id=inventory['id'],
            product=self.product,
        )
        sugar_entry = StockEntry.objects.get(
            stock_inventory_id=inventory['id'],
            product=self.zero_product,
        )

        response = self._post_json('api_delete_stock_inventory', {}, args=[inventory['id']])
        self.assertEqual(response.status_code, 200)
        self.assertFalse(StockInventory.objects.filter(pk=inventory['id']).exists())
        self.assertEqual(calculate_physical_stock_level(self.product), flour_stock_before)
        self.assertEqual(calculate_physical_stock_level(self.zero_product), sugar_stock_before)

        flour_reduction.refresh_from_db()
        sugar_entry.refresh_from_db()
        self.assertIsNone(flour_reduction.stock_inventory_id)
        self.assertIsNone(sugar_entry.stock_inventory_id)
        self.assertTrue(StockReduction.objects.filter(pk=flour_reduction.pk).exists())
        self.assertTrue(StockEntry.objects.filter(pk=sugar_entry.pk).exists())
