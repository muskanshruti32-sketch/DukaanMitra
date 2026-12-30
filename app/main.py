import os,json,csv,io,logging,re
from pathlib import Path
from datetime import datetime,timezone,timedelta
from contextlib import contextmanager
from fastapi import FastAPI,Depends,HTTPException,Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel,Field
from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parents[1]/'.env')
from .db import connect,init_db
from .auth import current_user,password_hash,token_for
from .llm import extract
logging.basicConfig(level=os.getenv('LOG_LEVEL','INFO')); log=logging.getLogger('shop')
app=FastAPI(title='AI Shop Assistant',version='1.0.0',description='Owner-approved sales, udhaar ledger, and stock management')
app.add_middleware(CORSMiddleware,allow_origins=os.getenv('CORS_ORIGINS','http://localhost:8000').split(','),allow_methods=['*'],allow_headers=['*'])
@app.on_event('startup')
def startup(): init_db()
class Signup(BaseModel): shop_name:str=Field(min_length=2,max_length=100); username:str=Field(min_length=3,max_length=80); password:str=Field(min_length=8,max_length=200)
class Login(BaseModel): username:str; password:str
class SaleText(BaseModel): text:str=Field(min_length=2,max_length=2000)
class ProductIn(BaseModel): name:str; aliases:list[str]=[]; unit:str='pcs'; price:float=Field(ge=0); stock:float=Field(ge=0); low_stock_threshold:float=Field(default=5,ge=0)
class CustomerIn(BaseModel): name:str; phone:str=''
class Approval(BaseModel): customer:str|None=None; items:list[dict]; paid:float=Field(default=0,ge=0)
class PaymentIn(BaseModel): customer_id:int; amount:float=Field(gt=0); sale_id:int|None=None; paid_at:str|None=None; note:str=''
class EditSale(BaseModel): items:list[dict]|None=None; customer_id:int|None=None
class ReminderIn(BaseModel): customer_id:int
@contextmanager
def dbtx():
 c=connect()
 try: yield c; c.commit()
 except Exception: c.rollback(); raise
 finally: c.close()
def rows(cur): return [dict(x) for x in cur.fetchall()]
def one(cur):
 x=cur.fetchone(); return dict(x) if x else None
def audit(c,uid,shop,entity,eid,action,before=None,after=None):
 c.execute('INSERT INTO audit(shop_id,user_id,entity,entity_id,action,before_json,after_json,created_at) VALUES(?,?,?,?,?,?,?,?)',(shop,uid,entity,eid,action,json.dumps(before,default=str) if before is not None else None,json.dumps(after,default=str) if after is not None else None,datetime.now(timezone.utc).isoformat()))
def shop_products(c,shop): return rows(c.execute('SELECT * FROM products WHERE shop_id=? ORDER BY name',(shop,)))
def owned(c,table,id,shop):
 if table not in ('products','customers','sales','drafts'): raise ValueError()
 return one(c.execute(f'SELECT * FROM {table} WHERE id=? AND shop_id=?',(id,shop)))
@app.get('/api/health')
def health(): return {'ok':True,'llm_mode':os.getenv('LLM_MODE','mock')}
@app.post('/api/auth/signup')
def signup(x:Signup):
 with dbtx() as c:
  try:
   cur=c.execute('INSERT INTO shops(name) VALUES(?)',(x.shop_name,)); shop=cur.lastrowid
   cur=c.execute('INSERT INTO users(shop_id,username,password_hash) VALUES(?,?,?)',(shop,x.username,password_hash(x.password))); user={'id':cur.lastrowid,'shop_id':shop,'username':x.username}
  except Exception as e: raise HTTPException(409,'Username already exists or shop details are invalid.') from e
 return {'token':token_for(user),'user':user}
@app.post('/api/auth/login')
def login(x:Login):
 c=connect(); u=one(c.execute('SELECT * FROM users WHERE username=?',(x.username,))); c.close()
 if not u or not __import__('hmac').compare_digest(u['password_hash'],password_hash(x.password)): raise HTTPException(401,'Username or password is incorrect.')
 return {'token':token_for(u),'user':{'id':u['id'],'shop_id':u['shop_id'],'username':u['username']}}
@app.get('/api/products')
def get_products(u=Depends(current_user)):
 c=connect(); out=shop_products(c,u['shop']); c.close(); return out
@app.post('/api/products')
def add_product(x:ProductIn,u=Depends(current_user)):
 with dbtx() as c:
  try: cur=c.execute('INSERT INTO products(shop_id,name,aliases,unit,price,stock,low_stock_threshold) VALUES(?,?,?,?,?,?,?)',(u['shop'],x.name,json.dumps(x.aliases),x.unit,x.price,x.stock,x.low_stock_threshold))
  except Exception as e: raise HTTPException(409,'Product name must be unique in this shop.') from e
  audit(c,u['uid'],u['shop'],'product',cur.lastrowid,'created',after=x.model_dump())
  return {'id':cur.lastrowid,**x.model_dump()}
@app.get('/api/customers')
def get_customers(u=Depends(current_user)):
 c=connect(); out=rows(c.execute("SELECT c.*,COALESCE((SELECT SUM(s.total-s.paid) FROM sales s WHERE s.customer_id=c.id AND s.status='approved'),0) AS balance,COALESCE((SELECT SUM(p.amount-p.applied_amount) FROM payments p WHERE p.customer_id=c.id AND p.reversed=0),0) AS advance_credit FROM customers c WHERE c.shop_id=? ORDER BY c.name",(u['shop'],))); c.close(); return out
@app.post('/api/customers')
def add_customer(x:CustomerIn,u=Depends(current_user)):
 with dbtx() as c:
  try: cur=c.execute('INSERT INTO customers(shop_id,name,phone) VALUES(?,?,?)',(u['shop'],x.name,x.phone))
  except Exception as e: raise HTTPException(409,'Customer already exists in this shop.') from e
  audit(c,u['uid'],u['shop'],'customer',cur.lastrowid,'created',after=x.model_dump()); return {'id':cur.lastrowid,**x.model_dump()}
@app.post('/api/sales/parse')
def parse_sale(x:SaleText,u=Depends(current_user)):
 c=connect(); products=shop_products(c,u['shop']); customers=rows(c.execute('SELECT * FROM customers WHERE shop_id=?',(u['shop'],))); c.close()
 warnings=[]
 stock_request=bool(re.search(r'\b(?:add|restock(?:ed)?|stock\s+up|replenish(?:ed)?|received)\b',x.text,re.I))
 if stock_request:
  low=x.text.lower(); product=None
  for p in products:
   if any(re.search(r'(?<!\w)'+re.escape(name.lower())+r'(?!\w)',low) for name in [p['name']]+json.loads(p['aliases'] or '[]')):
    product=p; break
  qtymatch=re.search(r'\b(?:add|restock(?:ed)?|stock\s+up|replenish(?:ed)?|received)\s+(\d+(?:\.\d+)?)\b',low) or re.search(r'\b(\d+(?:\.\d+)?)\s*(?:stocks?|units?)\b',low)
  quantity=float(qtymatch.group(1)) if qtymatch else None
  suggestion={'intent':'stock_in','product':product['name'] if product else None,'quantity':quantity,'unit':product['unit'] if product else None}
  if not product: warnings.append('No catalog product was confidently matched. Add the product to your catalog first.')
  if not quantity or quantity<=0: warnings.append('Enter a positive quantity to add to stock.')
 else:
  try: suggestion=extract(x.text,products,customers)
  except ValueError as e: raise HTTPException(502,str(e))
 if not stock_request:
  
  if not suggestion.get('items'): warnings.append('No catalog product was confidently matched. Add or select a product before approval.')
  for item in suggestion.get('items',[]):
   p=next((p for p in products if p['name'].lower()==str(item.get('product','')).lower()),None)
   if not p: warnings.append(f"Unknown product: {item.get('product','(missing name)')}"); continue
   if not item.get('quantity') or float(item['quantity'])<=0: warnings.append(f"Quantity is missing or invalid for {p['name']}.")
   if abs(float(item.get('unit_price',0))-float(p['price']))>0.01: warnings.append(f"Price differs from catalog for {p['name']} (catalog {p['price']:.2f}).")
   if float(item.get('quantity',0))>float(p['stock']): warnings.append(f"Insufficient stock: {p['name']} has {p['stock']} {p['unit']}.")
  if suggestion.get('customer') and not any(c['name'].lower()==suggestion['customer'].lower() for c in customers): warnings.append('Customer is not in this shop catalog.')
 now=datetime.now(timezone.utc).isoformat()
 with dbtx() as c:
  cur=c.execute('INSERT INTO drafts(shop_id,raw_text,suggestion,status,warnings,created_at) VALUES(?,?,?,\'pending\',?,?)',(u['shop'],x.text,json.dumps(suggestion),json.dumps(warnings),now))
  did=cur.lastrowid
 return {'draft_id':did,'suggestion':suggestion,'warnings':warnings,'requires_owner_approval':True}
@app.get('/api/drafts')
def drafts(u=Depends(current_user)):
 c=connect(); d=rows(c.execute('SELECT * FROM drafts WHERE shop_id=? AND status=\'pending\' ORDER BY id DESC',(u['shop'],))); c.close()
 for x in d: x['suggestion']=json.loads(x['suggestion']); x['warnings']=json.loads(x['warnings'])
 return d
def create_approved(c,u,did,x):
 d=owned(c,'drafts',did,u['shop'])
 if not d or d['status']!='pending': raise HTTPException(404,'Pending draft not found in this shop.')
 if json.loads(d['suggestion']).get('intent')=='stock_in': raise HTTPException(422,'This is a stock addition request. Use the stock approval action.')
 if not x.items: raise HTTPException(422,'Add at least one product line before approval.')
 normalized=[]; total=0
 for item in x.items:
  name=str(item.get('product','')).strip(); qty=float(item.get('quantity',0)); price=float(item.get('unit_price',-1))
  p=one(c.execute('SELECT * FROM products WHERE shop_id=? AND lower(name)=lower(?)',(u['shop'],name)))
  if not p: raise HTTPException(422,f'Product "{name}" is not in this shop catalog.')
  if qty<=0 or price<0: raise HTTPException(422,'Quantity must be positive and price cannot be negative.')
  if abs(price-float(p['price']))>0.01: raise HTTPException(422,f'Price mismatch for {name}: catalog price is {p["price"]:.2f}.')
  if qty>float(p['stock']): raise HTTPException(409,f'Insufficient stock for {name}: {p["stock"]} {p["unit"]} available.')
  normalized.append((p,qty,price)); total+=qty*price
 custid=None
 if x.customer:
  cust=one(c.execute('SELECT * FROM customers WHERE shop_id=? AND lower(name)=lower(?)',(u['shop'],x.customer)))
  if not cust: raise HTTPException(422,'Select a customer from this shop or leave customer blank.')
  custid=cust['id']
 if x.paid>total and not custid: raise HTTPException(422,'Select a customer so any payment above this sale total can be applied to their dues or kept as credit.')
 sale_paid=min(float(x.paid),float(total))
 now=datetime.now(timezone.utc).isoformat(); cur=c.execute('INSERT INTO sales(shop_id,customer_id,total,paid,status,created_at,source_draft_id) VALUES(?,?,?,? ,\'approved\',?,?)',(u['shop'],custid,total,sale_paid,now,did)); sid=cur.lastrowid
 for p,qty,price in normalized:
  c.execute('INSERT INTO sale_items(sale_id,product_id,quantity,unit_price) VALUES(?,?,?,?)',(sid,p['id'],qty,price)); c.execute('UPDATE products SET stock=stock-? WHERE id=? AND shop_id=?',(qty,p['id'],u['shop']))
 applied_total=sale_paid
 if custid and x.paid:
  # Apply sale payment first, then use any excess against older dues.
  left=max(0,float(x.paid)-sale_paid)
  older=rows(c.execute("SELECT * FROM sales WHERE shop_id=? AND customer_id=? AND status='approved' AND id<>? AND total>paid ORDER BY created_at,id",(u['shop'],custid,sid)))
  for old in older:
   part=min(left,float(old['total'])-float(old['paid'])); c.execute('UPDATE sales SET paid=paid+? WHERE id=?',(part,old['id'])); left-=part; applied_total+=part
   if left<=0.00001: break
  c.execute('INSERT INTO payments(shop_id,customer_id,sale_id,amount,applied_amount,paid_at,note) VALUES(?,?,?,?,?,?,?)',(u['shop'],custid,sid,x.paid,applied_total,now,'Payment at sale'))
 c.execute('UPDATE drafts SET status=\'approved\' WHERE id=? AND shop_id=?',(did,u['shop']))
 after={'total':total,'sale_paid':sale_paid,'amount_received':x.paid,'applied_to_customer_dues':applied_total,'advance_credit':round(float(x.paid)-applied_total,2),'items':[{'product':p['name'],'quantity':q,'unit_price':pr} for p,q,pr in normalized]}; audit(c,u['uid'],u['shop'],'sale',sid,'approved',after=after)
 return {'sale_id':sid,'total':total,'paid':sale_paid,'amount_received':float(x.paid),'applied_to_customer_dues':applied_total,'advance_credit':round(float(x.paid)-applied_total,2),'balance':round(total-sale_paid,2)}
@app.post('/api/drafts/{draft_id}/approve')
def approve(draft_id:int,x:Approval,u=Depends(current_user)):
 with dbtx() as c: return create_approved(c,u,draft_id,x)
@app.post('/api/drafts/{draft_id}/approve-stock')
def approve_stock(draft_id:int,u=Depends(current_user)):
 with dbtx() as c:
  d=owned(c,'drafts',draft_id,u['shop'])
  if not d or d['status']!='pending': raise HTTPException(404,'Pending draft not found in this shop.')
  suggestion=json.loads(d['suggestion'])
  if suggestion.get('intent')!='stock_in': raise HTTPException(422,'This draft is not a stock addition request.')
  quantity=suggestion.get('quantity'); name=suggestion.get('product')
  if not name or not quantity or float(quantity)<=0: raise HTTPException(422,'Product and positive quantity are required to approve stock addition.')
  p=one(c.execute('SELECT * FROM products WHERE shop_id=? AND lower(name)=lower(?)',(u['shop'],name)))
  if not p: raise HTTPException(404,'Product not found in this shop catalog.')
  c.execute('UPDATE products SET stock=stock+? WHERE id=? AND shop_id=?',(float(quantity),p['id'],u['shop']))
  c.execute("UPDATE drafts SET status='approved' WHERE id=? AND shop_id=?",(draft_id,u['shop']))
  after={'product':p['name'],'quantity_added':float(quantity),'stock_before':float(p['stock']),'stock_after':float(p['stock'])+float(quantity)}
  audit(c,u['uid'],u['shop'],'product',p['id'],'stock_received',before={'stock':float(p['stock'])},after=after)
  audit(c,u['uid'],u['shop'],'draft',draft_id,'stock_addition_approved',after=after)
  return {'ok':True,'product':p['name'],'quantity_added':float(quantity),'stock':float(p['stock'])+float(quantity)}
@app.post('/api/drafts/{draft_id}/decline')
def decline_draft(draft_id:int,u=Depends(current_user)):
 with dbtx() as c:
  d=owned(c,'drafts',draft_id,u['shop'])
  if not d or d['status']!='pending': raise HTTPException(404,'Pending draft not found in this shop.')
  c.execute("UPDATE drafts SET status='declined' WHERE id=? AND shop_id=?",(draft_id,u['shop']))
  audit(c,u['uid'],u['shop'],'draft',draft_id,'declined',before={'status':'pending'},after={'status':'declined'})
  return {'ok':True,'draft_id':draft_id,'status':'declined'}
@app.get('/api/sales')
def get_sales(u=Depends(current_user)):
 c=connect(); sales=rows(c.execute('SELECT s.*,c.name AS customer FROM sales s LEFT JOIN customers c ON c.id=s.customer_id WHERE s.shop_id=? AND s.status=\'approved\' ORDER BY s.id DESC',(u['shop'],)))
 for s in sales: s['items']=rows(c.execute('SELECT i.*,p.name AS product FROM sale_items i JOIN products p ON p.id=i.product_id WHERE i.sale_id=?',(s['id'],))); s['balance']=round(s['total']-s['paid'],2)
 c.close(); return sales
@app.post('/api/payments')
def payment(x:PaymentIn,u=Depends(current_user)):
 with dbtx() as c:
  cust=owned(c,'customers',x.customer_id,u['shop'])
  if not cust: raise HTTPException(404,'Customer not found in this shop.')
  if x.sale_id:
   sale=owned(c,'sales',x.sale_id,u['shop'])
   if not sale or sale['customer_id']!=cust['id'] or sale['status']!='approved': raise HTTPException(404,'Sale not found for this customer in this shop.')
   due=float(sale['total'])-float(sale['paid'])
   applied=min(float(x.amount),max(0,due))
   if applied: c.execute('UPDATE sales SET paid=paid+? WHERE id=? AND shop_id=?',(applied,sale['id'],u['shop']))
  else:
   due=one(c.execute('SELECT COALESCE(SUM(total-paid),0) AS amount FROM sales WHERE shop_id=? AND customer_id=? AND status=\'approved\'',(u['shop'],cust['id'])))['amount']
   applied=min(float(x.amount),max(0,float(due)))
   # apply oldest outstanding sales first, atomically
   left=applied
   for s in rows(c.execute('SELECT * FROM sales WHERE shop_id=? AND customer_id=? AND status=\'approved\' AND total>paid ORDER BY created_at,id',(u['shop'],cust['id']))):
    part=min(left,float(s['total'])-float(s['paid'])); c.execute('UPDATE sales SET paid=paid+? WHERE id=?',(part,s['id'])); left-=part
    if left<=0.00001: break
  when=x.paid_at or datetime.now(timezone.utc).isoformat(); cur=c.execute('INSERT INTO payments(shop_id,customer_id,sale_id,amount,applied_amount,paid_at,note) VALUES(?,?,?,?,?,?,?)',(u['shop'],cust['id'],x.sale_id,x.amount,applied,when,x.note)); audit(c,u['uid'],u['shop'],'payment',cur.lastrowid,'recorded',after={**x.model_dump(),'applied_amount':applied,'advance_credit':round(float(x.amount)-applied,2)}); return {'payment_id':cur.lastrowid,'amount_received':float(x.amount),'applied_to_dues':applied,'advance_credit':round(float(x.amount)-applied,2),'balance':round(max(0,float(due)-applied),2)}
@app.post('/api/sales/{sale_id}/reverse')
def reverse(sale_id:int,u=Depends(current_user)):
 with dbtx() as c:
  s=owned(c,'sales',sale_id,u['shop'])
  if not s or s['status']!='approved': raise HTTPException(404,'Approved sale not found in this shop.')
  if float(s['paid'])>0: raise HTTPException(409,'Reverse linked payments first or edit the sale after reconciling its payment history.')
  items=rows(c.execute('SELECT * FROM sale_items WHERE sale_id=?',(sale_id,)))
  for i in items: c.execute('UPDATE products SET stock=stock+? WHERE id=? AND shop_id=?',(i['quantity'],i['product_id'],u['shop']))
  c.execute('UPDATE sales SET status=\'reversed\' WHERE id=? AND shop_id=?',(sale_id,u['shop'])); audit(c,u['uid'],u['shop'],'sale',sale_id,'reversed',before=s,after={'status':'reversed'}); return {'ok':True}
@app.patch('/api/sales/{sale_id}')
def edit_sale(sale_id:int,x:EditSale,u=Depends(current_user)):
 with dbtx() as c:
  s=owned(c,'sales',sale_id,u['shop'])
  if not s or s['status']!='approved': raise HTTPException(404,'Approved sale not found in this shop.')
  if float(s['paid'])>0: raise HTTPException(409,'Reconcile or reverse payments before changing sale items.')
  before={'sale':s,'items':rows(c.execute('SELECT * FROM sale_items WHERE sale_id=?',(sale_id,)))}
  if x.customer_id is not None and x.customer_id and not owned(c,'customers',x.customer_id,u['shop']): raise HTTPException(404,'Customer not found in this shop.')
  if x.items is not None:
   old=before['items']; proposed=[]; total=0
   for it in x.items:
    p=one(c.execute('SELECT * FROM products WHERE shop_id=? AND lower(name)=lower(?)',(u['shop'],str(it.get('product','')))))
    if not p: raise HTTPException(422,'Product not found in this shop.')
    q=float(it.get('quantity',0)); price=float(it.get('unit_price',p['price']))
    if q<=0 or abs(price-float(p['price']))>.01: raise HTTPException(422,'Quantity or catalog price is invalid.')
    proposed.append((p,q,price)); total+=q*price
   for i in old: c.execute('UPDATE products SET stock=stock+? WHERE id=?',(i['quantity'],i['product_id']))
   for p,q,_ in proposed:
    current=one(c.execute('SELECT stock FROM products WHERE id=?',(p['id'],)))['stock']
    if q>float(current): raise HTTPException(409,f'Insufficient stock for {p["name"]}: {current} available.')
   c.execute('DELETE FROM sale_items WHERE sale_id=?',(sale_id,))
   for p,q,price in proposed: c.execute('INSERT INTO sale_items(sale_id,product_id,quantity,unit_price) VALUES(?,?,?,?)',(sale_id,p['id'],q,price)); c.execute('UPDATE products SET stock=stock-? WHERE id=?',(q,p['id']))
   c.execute('UPDATE sales SET total=?,customer_id=COALESCE(?,customer_id),version=version+1 WHERE id=?',(total,x.customer_id,sale_id))
  elif x.customer_id is not None: c.execute('UPDATE sales SET customer_id=?,version=version+1 WHERE id=?',(x.customer_id,sale_id))
  after=one(c.execute('SELECT * FROM sales WHERE id=?',(sale_id,))); audit(c,u['uid'],u['shop'],'sale',sale_id,'edited',before,after); return {'ok':True,'sale':after}
@app.get('/api/payments')
def get_payments(u=Depends(current_user)):
 c=connect(); out=rows(c.execute('SELECT p.*,c.name customer FROM payments p JOIN customers c ON c.id=p.customer_id WHERE p.shop_id=? AND p.reversed=0 ORDER BY p.paid_at DESC',(u['shop'],))); c.close(); return out
@app.get('/api/reports')
def reports(u=Depends(current_user)):
 c=connect(); today=datetime.now(timezone.utc).date(); daily=one(c.execute('SELECT COUNT(*) transactions,COALESCE(SUM(total),0) sales,COALESCE(SUM(total-paid),0) dues FROM sales WHERE shop_id=? AND status=\'approved\' AND date(created_at)=date(?)',(u['shop'],today.isoformat()))); weekly=one(c.execute('SELECT COUNT(*) transactions,COALESCE(SUM(total),0) sales,COALESCE(SUM(total-paid),0) dues FROM sales WHERE shop_id=? AND status=\'approved\' AND created_at>=?',(u['shop'],(datetime.now(timezone.utc)-timedelta(days=7)).isoformat())))
 by_product=rows(c.execute('SELECT p.name product,COALESCE(SUM(i.quantity),0) quantity,COALESCE(SUM(i.quantity*i.unit_price),0) sales FROM products p LEFT JOIN sale_items i ON i.product_id=p.id LEFT JOIN sales s ON s.id=i.sale_id AND s.status=\'approved\' WHERE p.shop_id=? GROUP BY p.id ORDER BY sales DESC',(u['shop'],)))
 customers=rows(c.execute('SELECT c.name customer,COALESCE(SUM(s.total),0) sales,COALESCE(SUM(s.total-s.paid),0) dues FROM customers c LEFT JOIN sales s ON s.customer_id=c.id AND s.status=\'approved\' WHERE c.shop_id=? GROUP BY c.id ORDER BY dues DESC',(u['shop'],)))
 alerts=[]
 for p in shop_products(c,u['shop']):
  recent=one(c.execute('SELECT COALESCE(SUM(i.quantity),0) sold FROM sale_items i JOIN sales s ON s.id=i.sale_id WHERE i.product_id=? AND s.status=\'approved\' AND s.created_at>=?',(p['id'],(datetime.now(timezone.utc)-timedelta(days=30)).isoformat())))['sold']; avg=float(recent)/30
  threshold=max(float(p['low_stock_threshold']),avg*7)
  if float(p['stock'])<=threshold: alerts.append({'product':p['name'],'stock':p['stock'],'daily_average_30d':round(avg,2),'alert_threshold':round(threshold,2)})
 c.close(); return {'daily':daily,'weekly':weekly,'products':by_product,'customers':customers,'low_stock':alerts}
@app.post('/api/reminders/draft')
def reminder(x:ReminderIn,u=Depends(current_user)):
 c=connect(); cust=owned(c,'customers',x.customer_id,u['shop'])
 if not cust: c.close(); raise HTTPException(404,'Customer not found in this shop.')
 due=one(c.execute('SELECT COALESCE(SUM(total-paid),0) due FROM sales WHERE shop_id=? AND customer_id=? AND status=\'approved\'',(u['shop'],cust['id'])))['due']; c.close()
 if os.getenv('LLM_MODE','mock')=='openai':
  from openai import OpenAI
  try: text=OpenAI(api_key=os.environ['OPENAI_API_KEY']).chat.completions.create(model=os.getenv('LLM_MODEL','gpt-4o-mini'),messages=[{'role':'system','content':'Draft a polite concise payment reminder. Never send it.'},{'role':'user','content':f'Customer {cust["name"]}; amount due {float(due):.2f}'}]).choices[0].message.content
  except Exception as e: log.exception('Reminder drafting failed'); raise HTTPException(502,'Reminder drafting failed. Try mock mode.') from e
 else: text=f"Hello {cust['name']}, our records show an outstanding balance of ₹{float(due):.2f}. Please settle it when convenient. Thank you."
 return {'customer':cust['name'],'balance':round(float(due),2),'draft':text,'requires_owner_review':True}
@app.get('/api/export/{kind}.csv')
def export(kind:str,u=Depends(current_user)):
 allowed={'sales':'SELECT s.id,s.created_at,c.name customer,s.total,s.paid,s.total-s.paid balance,s.status FROM sales s LEFT JOIN customers c ON c.id=s.customer_id WHERE s.shop_id=?','customers':'SELECT c.id,c.name,c.phone,COALESCE(SUM(s.total-s.paid),0) balance FROM customers c LEFT JOIN sales s ON s.customer_id=c.id AND s.status=\'approved\' WHERE c.shop_id=? GROUP BY c.id','payments':'SELECT id,customer_id,sale_id,amount,paid_at,note FROM payments WHERE shop_id=? AND reversed=0','inventory':'SELECT id,name,aliases,unit,price,stock,low_stock_threshold FROM products WHERE shop_id=?'}
 if kind not in allowed: raise HTTPException(404,'Export type must be sales, customers, payments, or inventory.')
 c=connect(); data=rows(c.execute(allowed[kind],(u['shop'],))); c.close(); out=io.StringIO()
 try:
  import pandas as pd
  pd.DataFrame(data).to_csv(out,index=False)
 except ImportError:
  fields=list(data[0]) if data else ['empty']; w=csv.DictWriter(out,fieldnames=fields); w.writeheader(); w.writerows(data)
 return Response(out.getvalue(),media_type='text/csv',headers={'Content-Disposition':f'attachment; filename={kind}.csv'})
@app.get('/api/audit')
def audit_log(u=Depends(current_user)):
 c=connect(); out=rows(c.execute('SELECT * FROM audit WHERE shop_id=? ORDER BY id DESC LIMIT 200',(u['shop'],))); c.close(); return out

@app.post('/api/payments/{payment_id}/reverse')
def reverse_payment(payment_id:int,u=Depends(current_user)):
 with dbtx() as c:
  p=one(c.execute('SELECT * FROM payments WHERE id=? AND shop_id=? AND reversed=0',(payment_id,u['shop'])))
  if not p: raise HTTPException(404,'Payment not found in this shop.')
  left=float(p['applied_amount'])
  sales=rows(c.execute("SELECT * FROM sales WHERE shop_id=? AND customer_id=? AND status='approved' AND paid>0 ORDER BY created_at DESC,id DESC",(u['shop'],p['customer_id'])))
  for s in sales:
   amount=min(left,float(s['paid'])); c.execute('UPDATE sales SET paid=paid-? WHERE id=?',(amount,s['id'])); left-=amount
   if left<=0.00001: break
  if left>0.001: raise HTTPException(409,'Payment cannot be reconciled with current sale balances.')
  c.execute('UPDATE payments SET reversed=1 WHERE id=? AND shop_id=?',(payment_id,u['shop']))
  audit(c,u['uid'],u['shop'],'payment',payment_id,'reversed',before=p,after={'reversed':True})
  return {'ok':True}
from fastapi.responses import HTMLResponse
from pathlib import Path
@app.get('/',response_class=HTMLResponse,include_in_schema=False)
def home(): return Path(__file__).resolve().parents[1].joinpath('frontend','index.html').read_text(encoding='utf-8')
