import os,re,json,logging
log=logging.getLogger('shop.llm')
def extract(text,products,customers):
    if os.getenv('LLM_MODE','mock').lower()=='openai':
        try:
            from openai import OpenAI
            client=OpenAI(api_key=os.environ['OPENAI_API_KEY'])
            prompt={'message':text,'products':products,'customers':customers,'format':{'customer': 'name or null','items':[{'product':'catalog name','quantity':1,'unit_price':0}],'paid':0}}
            r=client.chat.completions.create(model=os.getenv('LLM_MODEL','gpt-4o-mini'),response_format={'type':'json_object'},messages=[{'role':'system','content':'Extract shop sale suggestions as JSON only. Do not invent missing values. You propose only; an owner must approve.'},{'role':'user','content':json.dumps(prompt)}])
            return json.loads(r.choices[0].message.content)
        except Exception as e:
            log.exception('LLM extraction failed'); raise ValueError('LLM extraction failed. Check API configuration or switch LLM_MODE=mock.') from e
    low=text.lower(); chosen=None
    for p in products:
        names=[p['name']]+json.loads(p['aliases'] or '[]')
        if any(re.search(r'(?<!\w)'+re.escape(n.lower())+r'(?!\w)',low) for n in names): chosen=p; break
    if not chosen: return {'customer':None,'items':[],'paid':0}
    qtymatch=re.search(r'\b(\d+(?:\.\d+)?)\s*(?:x\s*)?'+re.escape(chosen['name'].lower()),low) or re.search(re.escape(chosen['name'].lower())+r'\s*(?:x\s*)?(\d+(?:\.\d+)?)\b',low)
    qty=float(qtymatch.group(1)) if qtymatch else 1
    paidmatch=re.search(r'(?:paid|cash|received)\s*(?:₹|rs\.?\s*)?(\d+(?:\.\d+)?)',low)
    cust=next((c['name'] for c in customers if c['name'].lower() in low),None)
    return {'customer':cust,'items':[{'product':chosen['name'],'quantity':qty,'unit_price':float(chosen['price'])}],'paid':float(paidmatch.group(1)) if paidmatch else 0}
