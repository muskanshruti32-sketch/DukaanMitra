import tempfile,unittest
from pathlib import Path
from fastapi.testclient import TestClient
from app import db
from app.main import app
class CoreFlows(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(); db.URL='sqlite:///'+str(Path(self.tmp.name)/'test.db'); db.init_db(); self.c=TestClient(app); self.c.__enter__()
 def tearDown(self): self.c.__exit__(None,None,None); self.tmp.cleanup()
 def shop(self,name='Corner'):
  d=self.c.post('/api/auth/signup',json={'shop_name':name,'username':name.lower()+'owner','password':'password123'}).json(); return {'Authorization':'Bearer '+d['token']}
 def product(self,h,name='Rice',price=10,stock=5): return self.c.post('/api/products',headers=h,json={'name':name,'aliases':['rice bag'] if name=='Rice' else [],'price':price,'stock':stock,'unit':'kg'}).json()
 def customer(self,h,name='Asha'): return self.c.post('/api/customers',headers=h,json={'name':name}).json()
 def approved(self,h):
  d=self.c.post('/api/sales/parse',headers=h,json={'text':'2 rice for Asha'}).json(); self.assertTrue(d['requires_owner_approval']); return self.c.post(f"/api/drafts/{d['draft_id']}/approve",headers=h,json=d['suggestion'])
 def test_owner_approval_stock_and_ledger(self):
  h=self.shop(); self.product(h); self.customer(h); d=self.c.post('/api/sales/parse',headers=h,json={'text':'2 rice for Asha'}).json(); self.assertEqual(self.c.get('/api/sales',headers=h).json(),[]); self.assertEqual(self.c.post(f"/api/drafts/{d['draft_id']}/approve",headers=h,json=d['suggestion']).status_code,200); self.assertEqual(self.c.get('/api/products',headers=h).json()[0]['stock'],3); self.assertEqual(self.c.get('/api/customers',headers=h).json()[0]['balance'],20)
 def test_stock_and_price_rejections_are_atomic(self):
  h=self.shop(); self.product(h,stock=1); self.customer(h); d=self.c.post('/api/sales/parse',headers=h,json={'text':'2 rice for Asha'}).json(); self.assertEqual(self.c.post(f"/api/drafts/{d['draft_id']}/approve",headers=h,json=d['suggestion']).status_code,409); self.assertEqual(self.c.get('/api/products',headers=h).json()[0]['stock'],1); d=self.c.post('/api/sales/parse',headers=h,json={'text':'rice for Asha'}).json(); bad=d['suggestion']; bad['items'][0]['unit_price']=1; self.assertEqual(self.c.post(f"/api/drafts/{d['draft_id']}/approve",headers=h,json=bad).status_code,422)
 def test_partial_payment_balance(self):
  h=self.shop(); self.product(h); self.customer(h); self.approved(h); cid=self.c.get('/api/customers',headers=h).json()[0]['id']; self.assertEqual(self.c.post('/api/payments',headers=h,json={'customer_id':cid,'amount':7}).status_code,200); self.assertEqual(self.c.get('/api/customers',headers=h).json()[0]['balance'],13); payment=self.c.get('/api/payments',headers=h).json()[0]; self.assertEqual(payment['amount'],7); self.assertEqual(self.c.post(f"/api/payments/{payment['id']}/reverse",headers=h).status_code,200); self.assertEqual(self.c.get('/api/customers',headers=h).json()[0]['balance'],20)
 def test_overpayment_clears_dues_and_keeps_customer_credit(self):
  h=self.shop(); self.product(h); self.customer(h); self.approved(h); cid=self.c.get('/api/customers',headers=h).json()[0]['id']; result=self.c.post('/api/payments',headers=h,json={'customer_id':cid,'amount':25}).json(); self.assertEqual(result['balance'],0); self.assertEqual(result['applied_to_dues'],20); self.assertEqual(result['advance_credit'],5); customer=self.c.get('/api/customers',headers=h).json()[0]; self.assertEqual(customer['balance'],0); self.assertEqual(customer['advance_credit'],5); self.assertEqual(self.c.post(f"/api/payments/{result['payment_id']}/reverse",headers=h).status_code,200); customer=self.c.get('/api/customers',headers=h).json()[0]; self.assertEqual(customer['balance'],20); self.assertEqual(customer['advance_credit'],0)
 def test_sale_approval_overpayment_cuts_old_dues(self):
  h=self.shop(); self.product(h); self.customer(h); self.approved(h); d=self.c.post('/api/sales/parse',headers=h,json={'text':'2 rice for Asha paid 25'}).json(); result=self.c.post(f"/api/drafts/{d['draft_id']}/approve",headers=h,json=d['suggestion']); self.assertEqual(result.status_code,200); self.assertEqual(result.json()['total'],20); self.assertEqual(result.json()['paid'],20); self.assertEqual(result.json()['applied_to_customer_dues'],25); customer=self.c.get('/api/customers',headers=h).json()[0]; self.assertEqual(customer['balance'],15); self.assertEqual(customer['advance_credit'],0)
 def test_pending_sale_can_be_declined_without_saving(self):
  h=self.shop(); self.product(h); self.customer(h); d=self.c.post('/api/sales/parse',headers=h,json={'text':'1 rice for Asha'}).json(); result=self.c.post(f"/api/drafts/{d['draft_id']}/decline",headers=h); self.assertEqual(result.status_code,200); self.assertEqual(result.json()['status'],'declined'); self.assertEqual(self.c.get('/api/sales',headers=h).json(),[]); self.assertEqual(self.c.get('/api/drafts',headers=h).json(),[])
 def test_plain_text_stock_addition_requires_approval(self):
  h=self.shop(); self.product(h,'Tea',price=120,stock=2); d=self.c.post('/api/sales/parse',headers=h,json={'text':'add 10 stocks of tea'}).json(); self.assertEqual(d['suggestion']['intent'],'stock_in'); self.assertEqual(d['suggestion']['quantity'],10); self.assertEqual(self.c.get('/api/products',headers=h).json()[0]['stock'],2); self.assertEqual(self.c.get('/api/sales',headers=h).json(),[]); result=self.c.post(f"/api/drafts/{d['draft_id']}/approve-stock",headers=h); self.assertEqual(result.status_code,200); self.assertEqual(result.json()['stock'],12); self.assertEqual(self.c.get('/api/products',headers=h).json()[0]['stock'],12)
 def test_edit_reverse_and_audit(self):
  h=self.shop(); self.product(h); self.customer(h); sid=self.approved(h).json()['sale_id']; self.assertEqual(self.c.patch(f'/api/sales/{sid}',headers=h,json={'items':[{'product':'Rice','quantity':3,'unit_price':10}]}).status_code,200); self.assertEqual(self.c.get('/api/products',headers=h).json()[0]['stock'],2); self.assertEqual(self.c.post(f'/api/sales/{sid}/reverse',headers=h).status_code,200); self.assertEqual(self.c.get('/api/products',headers=h).json()[0]['stock'],5); self.assertGreaterEqual(len(self.c.get('/api/audit',headers=h).json()),4)
 def test_shop_isolation(self):
  h1=self.shop('First'); h2=self.shop('Second'); self.product(h1,'Secret'); self.assertEqual(self.c.get('/api/products',headers=h2).json(),[]); self.assertEqual(self.c.get('/api/products').status_code,401)
if __name__=='__main__': unittest.main()
