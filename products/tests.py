import json
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from finance.models import Payment, SettlementAllocation
from products.cart_create_order import create_stock_reduction_for_order_item
from products.models import Cart, CartItem, Order, OrderItem, Price, PriceList, Product
from products.order_checklist_pdf import _aggregate_order_items
from products.views import _order_buyer_left_to_pay
from stock.models import StockReduction


class GratisOrderTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.buyer = User.objects.create_user('buyer', password='secret')
        self.staff = User.objects.create_user('staff', password='secret', is_staff=True)
        self.donor = User.objects.create_user('donor', password='secret')
        self.donor.profile.is_contributor = True
        self.donor.profile.save(update_fields=['is_contributor'])

        self.price_list = PriceList.objects.create(name='Standard', is_standard=True)
        profile = self.buyer.profile
        profile.price_list = self.price_list
        profile.name = 'Kupujący'
        profile.save(update_fields=['price_list', 'name'])

        self.paid = Product.objects.create(name='Mąka', type=Product.TYPE_ITEM)
        self.gratis = Product.objects.create(name='Miód', type=Product.TYPE_ITEM, is_gratis=True)
        self.shipment = Product.objects.create(
            name='Wysyłka',
            type=Product.TYPE_SHIPMENT,
            exclude_from_catalog=True,
        )
        for product, gross in (
            (self.paid, Decimal('150.00')),
            (self.gratis, Decimal('80.00')),
            (self.shipment, Decimal('0.00')),
        ):
            Price.objects.create(
                price_list=self.price_list,
                product=product,
                net_price=gross,
                gross_price=gross,
            )

    def _fill_cart(self, lines):
        cart = Cart.objects.create(user=self.buyer, buyer=self.buyer)
        for product, quantity, price in lines:
            CartItem.objects.create(
                cart=cart,
                product=product,
                quantity=quantity,
                price=price,
                is_gratis=bool(product.is_gratis),
            )
        return cart

    def _place_order(self, max_payable):
        self.client.force_login(self.buyer)
        with self.captureOnCommitCallbacks(execute=False):
            return self.client.post(
                reverse('api_create_order'),
                data=json.dumps({
                    'buyer_id': self.buyer.id,
                    'max_payable_amount': str(max_payable),
                }),
                content_type='application/json',
            )

    def test_product_edit_switch_saves_and_reloads(self):
        self.client.force_login(self.staff)
        response = self.client.post(
            reverse('api_admin_edit_product', args=[self.paid.id]),
            {
                'name': 'Mąka',
                'description': '',
                'vat': '23',
                'volume_value': '1',
                'volume_unit': 'pcs',
                'is_active': 'true',
                'is_gratis': 'true',
            },
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()['product']
        self.assertTrue(payload['is_gratis'])
        self.paid.refresh_from_db()
        self.assertTrue(self.paid.is_gratis)

        response = self.client.post(
            reverse('api_admin_edit_product', args=[self.paid.id]),
            {
                'name': 'Mąka',
                'description': '',
                'vat': '23',
                'volume_value': '1',
                'volume_unit': 'pcs',
                'is_active': 'true',
                'is_gratis': 'false',
            },
        )
        self.assertEqual(response.status_code, 200)
        self.paid.refresh_from_db()
        self.assertFalse(self.paid.is_gratis)

    def test_zero_gross_price_cannot_be_added_to_cart(self):
        price = Price.objects.get(price_list=self.price_list, product=self.paid)
        price.gross_price = Decimal('0.00')
        price.save(update_fields=['gross_price'])
        self.client.force_login(self.buyer)
        response = self.client.post(
            reverse('api_get_cart_items'),
            data=json.dumps({
                'buyer_id': self.buyer.id,
                'product_id': self.paid.id,
                'quantity': 1,
            }),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertFalse(CartItem.objects.exists())

    def test_mixed_order_snapshots_flag_and_splits_money(self):
        self._fill_cart([
            (self.paid, 1, Decimal('150.00')),
            (self.gratis, 1, Decimal('80.00')),
        ])
        response = self._place_order(Decimal('150.00'))
        self.assertEqual(response.status_code, 201, response.content)
        order_id = response.json()['order_id']
        order = self.buyer.buyer_orders.get(pk=order_id)
        order.refresh_from_db()

        self.assertEqual(order.total_cost, Decimal('245.00'))
        self.assertEqual(order.max_payable_amount, Decimal('165.00'))

        paid_line = order.items.get(product=self.paid)
        gratis_line = order.items.get(product=self.gratis)
        shipment_line = order.items.get(product=self.shipment)

        self.assertFalse(paid_line.is_gratis)
        self.assertEqual(paid_line.price, Decimal('150.00'))
        self.assertEqual(paid_line.catalog_price, Decimal('150.00'))
        self.assertIsNone(paid_line.buyer_id)

        self.assertTrue(gratis_line.is_gratis)
        self.assertEqual(gratis_line.price, Decimal('0.00'))
        self.assertEqual(gratis_line.catalog_price, Decimal('80.00'))
        self.assertIsNone(gratis_line.buyer_id)

        self.assertEqual(shipment_line.price, Decimal('15.00'))
        self.assertEqual(shipment_line.buyer_id, self.buyer.id)
        self.assertEqual(_order_buyer_left_to_pay(order), Decimal('15.00'))

        self.gratis.is_gratis = False
        self.gratis.save(update_fields=['is_gratis'])
        gratis_line.refresh_from_db()
        self.assertTrue(gratis_line.is_gratis)
        self.assertEqual(gratis_line.catalog_price, Decimal('80.00'))
        self.assertEqual(gratis_line.price, Decimal('0.00'))

    def test_max_payable_cannot_include_gratis_catalog_value(self):
        self._fill_cart([
            (self.paid, 1, Decimal('150.00')),
            (self.gratis, 1, Decimal('80.00')),
        ])
        response = self._place_order(Decimal('230.00'))
        self.assertEqual(response.status_code, 400)
        self.assertFalse(self.buyer.buyer_orders.exists())

    def test_gratis_only_order_pays_shipping(self):
        Price.objects.filter(product=self.gratis).update(gross_price=Decimal('250.00'))
        self._fill_cart([(self.gratis, 1, Decimal('250.00'))])
        response = self._place_order(Decimal('0.00'))
        self.assertEqual(response.status_code, 201, response.content)
        order = self.buyer.buyer_orders.get()
        self.assertEqual(order.total_cost, Decimal('265.00'))
        self.assertEqual(order.max_payable_amount, Decimal('15.00'))
        self.assertEqual(order.items.get(product=self.shipment).price, Decimal('15.00'))

    def test_shipping_is_free_when_payable_merchandise_reaches_threshold(self):
        Price.objects.filter(product=self.paid).update(gross_price=Decimal('200.00'))
        self._fill_cart([
            (self.paid, 1, Decimal('200.00')),
            (self.gratis, 1, Decimal('50.00')),
        ])
        response = self._place_order(Decimal('200.00'))
        self.assertEqual(response.status_code, 201, response.content)
        order = self.buyer.buyer_orders.get()
        self.assertEqual(order.total_cost, Decimal('250.00'))
        self.assertEqual(order.max_payable_amount, Decimal('200.00'))
        self.assertEqual(order.items.get(product=self.shipment).price, Decimal('0.00'))

    def test_assignment_leaves_gratis_unpaid_and_without_allocation(self):
        self._fill_cart([
            (self.paid, 1, Decimal('150.00')),
            (self.gratis, 1, Decimal('80.00')),
        ])
        response = self._place_order(Decimal('150.00'))
        order_id = response.json()['order_id']
        order = self.buyer.buyer_orders.get(pk=order_id)
        gratis_line = order.items.get(product=self.gratis)
        paid_line = order.items.get(product=self.paid)

        self.client.force_login(self.staff)
        with self.captureOnCommitCallbacks(execute=False):
            saved = self.client.post(
                reverse('finance:api_assign_contributions_to_order'),
                data=json.dumps({'order_id': order.id, 'assignments': []}),
                content_type='application/json',
            )
        self.assertEqual(saved.status_code, 200, saved.content)
        paid_line.refresh_from_db()
        gratis_line.refresh_from_db()
        self.assertEqual(paid_line.buyer_id, self.buyer.id)
        self.assertIsNone(gratis_line.buyer_id)
        self.assertEqual(gratis_line.price, Decimal('0.00'))
        self.assertFalse(SettlementAllocation.objects.filter(order_item=gratis_line).exists())

        payment = Payment.objects.create(
            amount=Decimal('80.00'),
            payment_type='contribution',
            description='wsparcie',
            related_user=self.donor,
            created_by=self.staff,
        )
        with self.captureOnCommitCallbacks(execute=False):
            rejected = self.client.post(
                reverse('finance:api_assign_contributions_to_order'),
                data=json.dumps({
                    'order_id': order.id,
                    'assignments': [{
                        'payment_id': payment.id,
                        'order_item_ids': [gratis_line.id],
                        'unit_price': '80.00',
                    }],
                }),
                content_type='application/json',
            )
        self.assertEqual(rejected.status_code, 400)
        gratis_line.refresh_from_db()
        self.assertIsNone(gratis_line.buyer_id)
        self.assertEqual(gratis_line.price, Decimal('0.00'))
        self.assertFalse(SettlementAllocation.objects.filter(order_item=gratis_line).exists())

    def test_no_stock_reduction_for_gratis_but_checklist_lists_it(self):
        self._fill_cart([
            (self.paid, 1, Decimal('150.00')),
            (self.gratis, 1, Decimal('80.00')),
        ])
        response = self._place_order(Decimal('150.00'))
        order = self.buyer.buyer_orders.get(pk=response.json()['order_id'])
        paid_line = order.items.get(product=self.paid)
        gratis_line = order.items.get(product=self.gratis)

        self.assertIsNone(create_stock_reduction_for_order_item(gratis_line, stock_type='physical'))
        created = create_stock_reduction_for_order_item(paid_line, stock_type='physical')
        self.assertIsNotNone(created)
        self.assertFalse(StockReduction.objects.filter(order_item=gratis_line).exists())
        self.assertEqual(StockReduction.objects.filter(order_item=paid_line).count(), 1)

        names = {row['product_name'] for row in _aggregate_order_items(order)}
        self.assertIn('Miód', names)
        self.assertIn('Mąka', names)
        self.assertIn('Wysyłka', names)


class ProductSalesTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.buyer = User.objects.create_user('buyer', password='secret')
        self.staff = User.objects.create_user('staff', password='secret', is_staff=True)

        self.price_list = PriceList.objects.create(name='Standard', is_standard=True)
        profile = self.buyer.profile
        profile.price_list = self.price_list
        profile.name = 'Kupujący'
        profile.save(update_fields=['price_list', 'name'])

        self.paid = Product.objects.create(name='Papier', type=Product.TYPE_ITEM)
        self.gratis = Product.objects.create(name='Miód', type=Product.TYPE_ITEM, is_gratis=True)
        self.unsold = Product.objects.create(name='Cukier', type=Product.TYPE_ITEM)
        self.shipment = Product.objects.create(
            name='Wysyłka',
            type=Product.TYPE_SHIPMENT,
            exclude_from_catalog=True,
        )
        for product, gross in (
            (self.paid, Decimal('10.00')),
            (self.gratis, Decimal('80.00')),
            (self.unsold, Decimal('5.00')),
            (self.shipment, Decimal('0.00')),
        ):
            Price.objects.create(
                price_list=self.price_list,
                product=product,
                net_price=gross,
                gross_price=gross,
            )

    def _fill_cart(self, lines):
        cart = Cart.objects.create(user=self.buyer, buyer=self.buyer)
        for product, quantity, price in lines:
            CartItem.objects.create(
                cart=cart,
                product=product,
                quantity=quantity,
                price=price,
                is_gratis=bool(product.is_gratis),
            )
        return cart

    def _place_order(self, max_payable):
        self.client.force_login(self.buyer)
        with self.captureOnCommitCallbacks(execute=False):
            return self.client.post(
                reverse('api_create_order'),
                data=json.dumps({
                    'buyer_id': self.buyer.id,
                    'max_payable_amount': str(max_payable),
                }),
                content_type='application/json',
            )

    def _sales(self, period='all', include_shipments=False):
        self.client.force_login(self.staff)
        params = {'period': period}
        if include_shipments:
            params['include_shipments'] = '1'
        response = self.client.get(reverse('api_admin_product_sales'), params)
        self.assertEqual(response.status_code, 200, response.content)
        return {row['product_id']: row for row in response.json()['rows']}

    def test_sales_uses_catalog_price_snapshot_after_price_list_change(self):
        self._fill_cart([(self.paid, 2, Decimal('10.00'))])
        response = self._place_order(Decimal('20.00'))
        self.assertEqual(response.status_code, 201, response.content)

        Price.objects.filter(product=self.paid).update(gross_price=Decimal('99.00'))
        rows = self._sales()
        self.assertEqual(rows[self.paid.id]['quantity_sold'], 2)
        self.assertEqual(rows[self.paid.id]['total_value'], '20.00')
        self.assertEqual(rows[self.unsold.id]['quantity_sold'], 0)
        self.assertEqual(rows[self.unsold.id]['total_value'], '0.00')

    def test_gratis_is_valued_at_catalog_price(self):
        self._fill_cart([
            (self.paid, 1, Decimal('10.00')),
            (self.gratis, 1, Decimal('80.00')),
        ])
        response = self._place_order(Decimal('10.00'))
        self.assertEqual(response.status_code, 201, response.content)

        gratis_line = OrderItem.objects.get(product=self.gratis)
        self.assertEqual(gratis_line.price, Decimal('0.00'))
        self.assertEqual(gratis_line.catalog_price, Decimal('80.00'))

        rows = self._sales()
        self.assertEqual(rows[self.gratis.id]['quantity_sold'], 1)
        self.assertEqual(rows[self.gratis.id]['total_value'], '80.00')

    def test_discounted_settlement_price_is_ignored(self):
        self._fill_cart([(self.paid, 1, Decimal('10.00'))])
        response = self._place_order(Decimal('10.00'))
        self.assertEqual(response.status_code, 201, response.content)

        paid_line = OrderItem.objects.get(product=self.paid)
        paid_line.price = Decimal('4.00')
        paid_line.save(update_fields=['price'])
        paid_line.refresh_from_db()
        self.assertEqual(paid_line.catalog_price, Decimal('10.00'))

        rows = self._sales()
        self.assertEqual(rows[self.paid.id]['quantity_sold'], 1)
        self.assertEqual(rows[self.paid.id]['total_value'], '10.00')

    def test_period_filter_excludes_older_orders(self):
        self._fill_cart([(self.paid, 1, Decimal('10.00'))])
        recent = self._place_order(Decimal('10.00'))
        self.assertEqual(recent.status_code, 201, recent.content)

        self._fill_cart([(self.paid, 1, Decimal('10.00'))])
        older = self._place_order(Decimal('10.00'))
        self.assertEqual(older.status_code, 201, older.content)
        older_order = Order.objects.get(pk=older.json()['order_id'])
        Order.objects.filter(pk=older_order.pk).update(
            created_at=timezone.now() - timedelta(days=120),
        )

        quarter_rows = self._sales(period='quarter')
        self.assertEqual(quarter_rows[self.paid.id]['quantity_sold'], 1)
        self.assertEqual(quarter_rows[self.paid.id]['total_value'], '10.00')

        all_rows = self._sales(period='all')
        self.assertEqual(all_rows[self.paid.id]['quantity_sold'], 2)
        self.assertEqual(all_rows[self.paid.id]['total_value'], '20.00')
