import json,sys
from datetime import datetime,timezone
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parents[1]/'.env')
from app.db import connect,init_db
from app.auth import password_hash

init_db(); c=connect(); now=datetime.now(timezone.utc).isoformat()
user=c.execute('SELECT * FROM users WHERE username=?',('demo',)).fetchone()
if user:
    shop_id=user['shop_id']
else:
    cur=c.execute('INSERT INTO shops(name) VALUES(?)',('Demo Kirana',)); shop_id=cur.lastrowid
    cur=c.execute('INSERT INTO users(shop_id,username,password_hash) VALUES(?,?,?)',(shop_id,'demo',password_hash('demo12345')))
    user={'id':cur.lastrowid,'shop_id':shop_id,'username':'demo'}
    print('Created demo shop and owner.')

product_specs=[('Rice',['rice bag','basmati'],65,'kg',24,5),('Milk',['doodh'],30,'litre',16,4),('Tea',['chai'],120,'pack',8,3)]
products={}
for name,aliases,price,unit,stock,threshold in product_specs:
    p=c.execute('SELECT * FROM products WHERE shop_id=? AND lower(name)=lower(?)',(shop_id,name)).fetchone()
    if not p:
        cur=c.execute('INSERT INTO products(shop_id,name,aliases,unit,price,stock,low_stock_threshold) VALUES(?,?,?,?,?,?,?)',(shop_id,name,json.dumps(aliases),unit,price,stock,threshold))
        p=c.execute('SELECT * FROM products WHERE id=?',(cur.lastrowid,)).fetchone()
    products[name]=dict(p)
customers={}
for name,phone in [('Asha','9990000001'),('Ravi','9990000002')]:
    customer=c.execute('SELECT * FROM customers WHERE shop_id=? AND lower(name)=lower(?)',(shop_id,name)).fetchone()
    if not customer:
        cur=c.execute('INSERT INTO customers(shop_id,name,phone) VALUES(?,?,?)',(shop_id,name,phone))
        customer=c.execute('SELECT * FROM customers WHERE id=?',(cur.lastrowid,)).fetchone()
    customers[name]=dict(customer)

existing=c.execute('SELECT COUNT(*) AS n FROM sales WHERE shop_id=?',(shop_id,)).fetchone()['n']
if not existing:
    sample_sales=[('Asha','Rice',2,50,'Sample rice sale with partial payment'),('Ravi','Milk',2,0,'Sample milk sale on credit'),('Asha','Tea',7,400,'Sample tea sale with partial payment')]
    for cname,pname,qty,paid,note in sample_sales:
        p=products[pname]; customer=customers[cname]; total=round(float(p['price'])*qty,2)
        cur=c.execute('INSERT INTO sales(shop_id,customer_id,total,paid,status,created_at) VALUES(?,?,?,? ,\'approved\',?)',(shop_id,customer['id'],total,paid,now))
        sale_id=cur.lastrowid
        c.execute('INSERT INTO sale_items(sale_id,product_id,quantity,unit_price) VALUES(?,?,?,?)',(sale_id,p['id'],qty,p['price']))
        c.execute('UPDATE products SET stock=stock-? WHERE id=?',(qty,p['id']))
        if paid:
            c.execute('INSERT INTO payments(shop_id,customer_id,sale_id,amount,applied_amount,paid_at,note) VALUES(?,?,?,?,?,?,?)',(shop_id,customer['id'],sale_id,paid,paid,now,note))
        after={'customer':cname,'product':pname,'quantity':qty,'total':total,'paid':paid}
        c.execute('INSERT INTO audit(shop_id,user_id,entity,entity_id,action,after_json,created_at) VALUES(?,?,?,?,?,?,?)',(shop_id,user['id'],'sale',sale_id,'approved',json.dumps(after),now))
    print('Added 3 approved sales and linked partial payments.')

pending=c.execute("SELECT id FROM drafts WHERE shop_id=? AND status='pending'",(shop_id,)).fetchone()
if not pending:
    suggestion={'customer':'Asha','items':[{'product':'Rice','quantity':1,'unit_price':float(products['Rice']['price'])}],'paid':0}
    c.execute('INSERT INTO drafts(shop_id,raw_text,suggestion,status,warnings,created_at) VALUES(?,?,?,\'pending\',?,?)',(shop_id,'1 rice for Asha, pay later',json.dumps(suggestion),json.dumps([]),now))
    print('Added one pending sale for owner approval.')
c.commit(); c.close()
print('Seed ready: Demo Kirana | login demo / demo12345 | 3 products | 2 customers | 3 sales | 2 payments | 1 pending approval')
