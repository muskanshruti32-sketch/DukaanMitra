import os,base64,json,hmac,hashlib,time
from fastapi import Header,HTTPException
SECRET=os.getenv('AUTH_SECRET','local-demo-secret-change-me').encode()
def password_hash(password): return hashlib.pbkdf2_hmac('sha256',password.encode(),SECRET,180000).hex()
def token_for(user):
    payload=base64.urlsafe_b64encode(json.dumps({'uid':user['id'],'shop':user['shop_id'],'exp':int(time.time())+86400}).encode()).decode().rstrip('=')
    sig=hmac.new(SECRET,payload.encode(),hashlib.sha256).hexdigest(); return payload+'.'+sig
def parse_token(token):
    try:
        p,s=token.split('.'); expected=hmac.new(SECRET,p.encode(),hashlib.sha256).hexdigest()
        if not hmac.compare_digest(s,expected): raise ValueError()
        data=json.loads(base64.urlsafe_b64decode(p+'='*(-len(p)%4)))
        if data['exp']<time.time(): raise ValueError()
        return data
    except Exception: raise HTTPException(401,'Invalid or expired session. Log in again.')
def current_user(authorization:str|None=Header(default=None)):
    if not authorization or not authorization.startswith('Bearer '): raise HTTPException(401,'Please log in to access shop records.')
    return parse_token(authorization[7:])
