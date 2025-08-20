from fastapi import FastAPI, APIRouter, HTTPException, Depends, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from dotenv import load_dotenv
from starlette.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
import os
import logging
import secrets
import string
from pathlib import Path
from pydantic import BaseModel, Field, EmailStr
from typing import List, Optional, Dict
import uuid
from datetime import datetime, timedelta, timezone
import bcrypt
import jwt
from emergentintegrations.payments.stripe.checkout import (
    StripeCheckout, CheckoutSessionResponse, CheckoutStatusResponse, 
    CheckoutSessionRequest
)

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env')

# MongoDB connection
mongo_url = os.environ['MONGO_URL']
client = AsyncIOMotorClient(mongo_url)
db = client[os.environ['DB_NAME']]

# Create the main app without a prefix
app = FastAPI()

# Create a router with the /api prefix
api_router = APIRouter(prefix="/api")

# Security
security = HTTPBearer(auto_error=False)
SECRET_KEY = os.environ.get('SECRET_KEY', 'your-secret-key-change-in-production')
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 30

# Constants
REFERRAL_REWARD = 10.0  # $10 per referral
MIN_PAYOUT_AMOUNT = 25.0  # Minimum $25 for payout

# Models
class UserCreate(BaseModel):
    email: EmailStr
    password: str
    referral_code: Optional[str] = None

class UserLogin(BaseModel):
    email: EmailStr
    password: str

class RechargeRequest(BaseModel):
    amount: float

class User(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    email: EmailStr
    referral_code: str
    total_earnings: float = 0.0
    available_balance: float = 0.0
    total_referrals: int = 0
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

class UserResponse(BaseModel):
    id: str
    email: str
    referral_code: str
    total_earnings: float
    available_balance: float
    total_referrals: int
    created_at: datetime

class Referral(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    referrer_id: str
    referred_email: EmailStr
    status: str = "pending"  # pending, completed, failed
    reward_amount: float = REFERRAL_REWARD
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

class PayoutRequest(BaseModel):
    amount: float

class Payout(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    user_id: str
    amount: float
    status: str = "pending"  # pending, processing, completed, failed
    stripe_session_id: Optional[str] = None
    requested_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    processed_at: Optional[datetime] = None

class PaymentTransaction(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    user_id: str
    amount: float
    currency: str = "usd"
    session_id: str
    payment_status: str = "pending"  # pending, paid, failed, expired
    transaction_type: str = "payout"  # payout, recharge
    metadata: Dict[str, str] = {}
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

class Recharge(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    user_id: str
    amount: float
    status: str = "pending"  # pending, completed, failed
    stripe_session_id: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    processed_at: Optional[datetime] = None

class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"

class DashboardStats(BaseModel):
    total_earnings: float
    available_balance: float
    total_referrals: int
    pending_referrals: int
    recent_referrals: List[dict]

# Utility functions
def generate_referral_code():
    """Generate a unique 8-character referral code"""
    return ''.join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(8))

def hash_password(password: str) -> str:
    """Hash password using bcrypt"""
    return bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')

def verify_password(password: str, hashed_password: str) -> bool:
    """Verify password against hash"""
    return bcrypt.checkpw(password.encode('utf-8'), hashed_password.encode('utf-8'))

def create_access_token(data: dict):
    """Create JWT access token"""
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)

async def get_current_user(credentials: HTTPAuthorizationCredentials = Depends(security)):
    """Get current user from JWT token"""
    if not credentials:
        raise HTTPException(status_code=401, detail="Not authenticated")
    
    try:
        payload = jwt.decode(credentials.credentials, SECRET_KEY, algorithms=[ALGORITHM])
        user_id: str = payload.get("sub")
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid token")
        
        user = await db.users.find_one({"id": user_id})
        if user is None:
            raise HTTPException(status_code=401, detail="User not found")
        
        return User(**user)
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid token")

# Authentication routes
@api_router.post("/auth/register", response_model=Token)
async def register(user_data: UserCreate):
    # Check if user already exists
    existing_user = await db.users.find_one({"email": user_data.email})
    if existing_user:
        raise HTTPException(status_code=400, detail="Email already registered")
    
    # Generate unique referral code
    referral_code = generate_referral_code()
    while await db.users.find_one({"referral_code": referral_code}):
        referral_code = generate_referral_code()
    
    # Create user
    user = User(
        email=user_data.email,
        referral_code=referral_code
    )
    user_dict = user.dict()
    user_dict["password"] = hash_password(user_data.password)
    
    await db.users.insert_one(user_dict)
    
    # Process referral if provided
    if user_data.referral_code:
        referrer = await db.users.find_one({"referral_code": user_data.referral_code})
        if referrer:
            # Create referral record
            referral = Referral(
                referrer_id=referrer["id"],
                referred_email=user_data.email,
                status="completed"
            )
            await db.referrals.insert_one(referral.dict())
            
            # Update referrer's earnings
            await db.users.update_one(
                {"id": referrer["id"]},
                {
                    "$inc": {
                        "total_earnings": REFERRAL_REWARD,
                        "available_balance": REFERRAL_REWARD,
                        "total_referrals": 1
                    }
                }
            )
    
    # Create access token
    access_token = create_access_token(data={"sub": user.id})
    return Token(access_token=access_token)

@api_router.post("/auth/login", response_model=Token)
async def login(user_data: UserLogin):
    user = await db.users.find_one({"email": user_data.email})
    if not user or not verify_password(user_data.password, user["password"]):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    
    access_token = create_access_token(data={"sub": user["id"]})
    return Token(access_token=access_token)

# User routes
@api_router.get("/user/profile", response_model=UserResponse)
async def get_profile(current_user: User = Depends(get_current_user)):
    return UserResponse(**current_user.dict())

@api_router.get("/user/dashboard", response_model=DashboardStats)
async def get_dashboard(current_user: User = Depends(get_current_user)):
    # Get recent referrals
    recent_referrals = await db.referrals.find(
        {"referrer_id": current_user.id}
    ).sort("created_at", -1).limit(5).to_list(length=None)
    
    # Count pending referrals
    pending_referrals = await db.referrals.count_documents({
        "referrer_id": current_user.id,
        "status": "pending"
    })
    
    return DashboardStats(
        total_earnings=current_user.total_earnings,
        available_balance=current_user.available_balance,
        total_referrals=current_user.total_referrals,
        pending_referrals=pending_referrals,
        recent_referrals=[
            {
                "email": ref["referred_email"],
                "status": ref["status"],
                "amount": ref["reward_amount"],
                "date": ref["created_at"].isoformat()
            }
            for ref in recent_referrals
        ]
    )

# Payout routes
@api_router.post("/payout/request")
async def request_payout(payout_data: PayoutRequest, current_user: User = Depends(get_current_user)):
    if payout_data.amount < MIN_PAYOUT_AMOUNT:
        raise HTTPException(
            status_code=400, 
            detail=f"Minimum payout amount is ${MIN_PAYOUT_AMOUNT}"
        )
    
    if payout_data.amount > current_user.available_balance:
        raise HTTPException(status_code=400, detail="Insufficient balance")
    
    # Create payout record
    payout = Payout(
        user_id=current_user.id,
        amount=payout_data.amount
    )
    await db.payouts.insert_one(payout.dict())
    
    # Deduct from available balance
    await db.users.update_one(
        {"id": current_user.id},
        {"$inc": {"available_balance": -payout_data.amount}}
    )
    
    return {"message": "Payout requested successfully", "payout_id": payout.id}

@api_router.get("/payout/history")
async def get_payout_history(current_user: User = Depends(get_current_user)):
    payouts = await db.payouts.find(
        {"user_id": current_user.id}
    ).sort("requested_at", -1).to_list(length=None)
    
    return [
        {
            "id": payout["id"],
            "amount": payout["amount"],
            "status": payout["status"],
            "requested_at": payout["requested_at"].isoformat(),
            "processed_at": payout.get("processed_at").isoformat() if payout.get("processed_at") else None
        }
        for payout in payouts
    ]

# Payment routes for Stripe integration
@api_router.post("/payments/recharge/session", response_model=CheckoutSessionResponse)
async def create_recharge_session(request: Request, recharge_data: RechargeRequest, current_user: User = Depends(get_current_user)):
    try:
        api_key = os.environ.get('STRIPE_API_KEY')
        if not api_key:
            raise HTTPException(status_code=500, detail="Stripe API key not configured")
        
        # Validate amount
        if recharge_data.amount < 1.0:
            raise HTTPException(status_code=400, detail="Minimum recharge amount is $1")
        
        if recharge_data.amount > 1000.0:
            raise HTTPException(status_code=400, detail="Maximum recharge amount is $1000")
        
        amount = float(recharge_data.amount)
        
        # Get origin URL from request
        origin_url = str(request.base_url).rstrip('/')
        
        # Create success and cancel URLs
        success_url = f"{origin_url}/dashboard?recharge_session_id={{CHECKOUT_SESSION_ID}}"
        cancel_url = f"{origin_url}/dashboard"
        
        # Initialize Stripe checkout
        host_url = str(request.base_url)
        webhook_url = f"{host_url}api/webhook/stripe"
        stripe_checkout = StripeCheckout(api_key=api_key, webhook_url=webhook_url)
        
        # Create checkout session for recharge
        checkout_request = CheckoutSessionRequest(
            amount=amount,
            currency="usd",
            success_url=success_url,
            cancel_url=cancel_url,
            metadata={
                "user_id": current_user.id,
                "type": "recharge",
                "email": current_user.email
            }
        )
        
        session = await stripe_checkout.create_checkout_session(checkout_request)
        
        # Create payment transaction record
        payment_transaction = PaymentTransaction(
            user_id=current_user.id,
            amount=amount,
            currency="usd",
            session_id=session.session_id,
            payment_status="pending",
            transaction_type="recharge",
            metadata={
                "user_id": current_user.id,
                "type": "recharge",
                "email": current_user.email
            }
        )
        
        await db.payment_transactions.insert_one(payment_transaction.dict())
        
        # Create recharge record
        recharge = Recharge(
            user_id=current_user.id,
            amount=amount,
            status="pending",
            stripe_session_id=session.session_id
        )
        
        await db.recharges.insert_one(recharge.dict())
        
        return session
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@api_router.get("/payments/recharge/status/{session_id}", response_model=CheckoutStatusResponse)
async def get_recharge_status(session_id: str, current_user: User = Depends(get_current_user)):
    try:
        api_key = os.environ.get('STRIPE_API_KEY')
        if not api_key:
            raise HTTPException(status_code=500, detail="Stripe API key not configured")
        
        # Initialize Stripe checkout
        stripe_checkout = StripeCheckout(api_key=api_key, webhook_url="")
        
        # Get checkout status
        checkout_status = await stripe_checkout.get_checkout_status(session_id)
        
        # Update payment transaction
        transaction = await db.payment_transactions.find_one({"session_id": session_id})
        if transaction and transaction["payment_status"] != "paid":
            # Update transaction status
            await db.payment_transactions.update_one(
                {"session_id": session_id},
                {
                    "$set": {
                        "payment_status": checkout_status.payment_status,
                        "updated_at": datetime.now(timezone.utc)
                    }
                }
            )
            
            # If payment is successful and it's a recharge, update user balance
            if checkout_status.payment_status == "paid" and transaction.get("transaction_type") == "recharge":
                # Update recharge record
                await db.recharges.update_one(
                    {"stripe_session_id": session_id},
                    {
                        "$set": {
                            "status": "completed",
                            "processed_at": datetime.now(timezone.utc)
                        }
                    }
                )
                
                # Add to available balance
                await db.users.update_one(
                    {"id": current_user.id},
                    {"$inc": {"available_balance": transaction["amount"]}}
                )
        
        return checkout_status
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@api_router.get("/recharge/history")
async def get_recharge_history(current_user: User = Depends(get_current_user)):
    recharges = await db.recharges.find(
        {"user_id": current_user.id}
    ).sort("created_at", -1).to_list(length=None)
    
    return [
        {
            "id": recharge["id"],
            "amount": recharge["amount"],
            "status": recharge["status"],
            "created_at": recharge["created_at"].isoformat(),
            "processed_at": recharge.get("processed_at").isoformat() if recharge.get("processed_at") else None
        }
        for recharge in recharges
    ]

# Payment routes for Stripe integration
@api_router.post("/payments/checkout/session", response_model=CheckoutSessionResponse)
async def create_checkout_session(request: Request, current_user: User = Depends(get_current_user)):
    try:
        # Fixed payout packages - user selects amount based on their balance
        api_key = os.environ.get('STRIPE_API_KEY')
        if not api_key:
            raise HTTPException(status_code=500, detail="Stripe API key not configured")
        
        # Get user's available balance for payout
        available_amount = current_user.available_balance
        if available_amount < MIN_PAYOUT_AMOUNT:
            raise HTTPException(
                status_code=400, 
                detail=f"Insufficient balance. Minimum payout is ${MIN_PAYOUT_AMOUNT}"
            )
        
        # Use the user's available balance as payout amount
        amount = float(available_amount)
        
        # Get origin URL from request
        origin_url = str(request.base_url).rstrip('/')
        
        # Create success and cancel URLs
        success_url = f"{origin_url}/dashboard?session_id={{CHECKOUT_SESSION_ID}}"
        cancel_url = f"{origin_url}/dashboard"
        
        # Initialize Stripe checkout
        host_url = str(request.base_url)
        webhook_url = f"{host_url}api/webhook/stripe"
        stripe_checkout = StripeCheckout(api_key=api_key, webhook_url=webhook_url)
        
        # Create checkout session for payout (negative transaction)
        checkout_request = CheckoutSessionRequest(
            amount=amount,
            currency="usd",
            success_url=success_url,
            cancel_url=cancel_url,
            metadata={
                "user_id": current_user.id,
                "type": "payout",
                "email": current_user.email
            }
        )
        
        session = await stripe_checkout.create_checkout_session(checkout_request)
        
        # Create payment transaction record
        payment_transaction = PaymentTransaction(
            user_id=current_user.id,
            amount=amount,
            currency="usd",
            session_id=session.session_id,
            payment_status="pending",
            metadata={
                "user_id": current_user.id,
                "type": "payout",
                "email": current_user.email
            }
        )
        
        await db.payment_transactions.insert_one(payment_transaction.dict())
        
        return session
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@api_router.get("/payments/checkout/status/{session_id}", response_model=CheckoutStatusResponse)
async def get_checkout_status(session_id: str, current_user: User = Depends(get_current_user)):
    try:
        api_key = os.environ.get('STRIPE_API_KEY')
        if not api_key:
            raise HTTPException(status_code=500, detail="Stripe API key not configured")
        
        # Initialize Stripe checkout
        stripe_checkout = StripeCheckout(api_key=api_key, webhook_url="")
        
        # Get checkout status
        checkout_status = await stripe_checkout.get_checkout_status(session_id)
        
        # Update payment transaction
        transaction = await db.payment_transactions.find_one({"session_id": session_id})
        if transaction and transaction["payment_status"] != "paid":
            # Update transaction status
            await db.payment_transactions.update_one(
                {"session_id": session_id},
                {
                    "$set": {
                        "payment_status": checkout_status.payment_status,
                        "updated_at": datetime.now(timezone.utc)
                    }
                }
            )
            
            # If payment is successful and it's a payout, update user balance
            if checkout_status.payment_status == "paid" and transaction.get("metadata", {}).get("type") == "payout":
                # Create payout record
                payout = Payout(
                    user_id=current_user.id,
                    amount=transaction["amount"],
                    status="completed",
                    stripe_session_id=session_id,
                    processed_at=datetime.now(timezone.utc)
                )
                await db.payouts.insert_one(payout.dict())
                
                # Deduct from available balance
                await db.users.update_one(
                    {"id": current_user.id},
                    {"$inc": {"available_balance": -transaction["amount"]}}
                )
        
        return checkout_status
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@api_router.post("/webhook/stripe")
async def stripe_webhook(request: Request):
    try:
        api_key = os.environ.get('STRIPE_API_KEY')
        if not api_key:
            raise HTTPException(status_code=500, detail="Stripe API key not configured")
        
        # Get webhook body and signature
        webhook_body = await request.body()
        stripe_signature = request.headers.get("Stripe-Signature")
        
        if not stripe_signature:
            raise HTTPException(status_code=400, detail="Missing Stripe signature")
        
        # Initialize Stripe checkout
        host_url = str(request.base_url)
        webhook_url = f"{host_url}api/webhook/stripe"
        stripe_checkout = StripeCheckout(api_key=api_key, webhook_url=webhook_url)
        
        # Handle webhook
        webhook_response = await stripe_checkout.handle_webhook(webhook_body, stripe_signature)
        
        # Process webhook based on event type
        if webhook_response.event_type == "checkout.session.completed":
            # Update payment transaction
            await db.payment_transactions.update_one(
                {"session_id": webhook_response.session_id},
                {
                    "$set": {
                        "payment_status": webhook_response.payment_status,
                        "updated_at": datetime.now(timezone.utc)
                    }
                }
            )
        
        return {"status": "success"}
        
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

# Include the router in the main app
app.include_router(api_router)

app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=os.environ.get('CORS_ORIGINS', '*').split(','),
    allow_methods=["*"],
    allow_headers=["*"],
)

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

@app.on_event("shutdown")
async def shutdown_db_client():
    client.close()