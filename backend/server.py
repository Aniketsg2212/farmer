from dotenv import load_dotenv
load_dotenv()

from fastapi import FastAPI, APIRouter, HTTPException, Request, Response, Depends
from starlette.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
import os
import logging
from pathlib import Path
from pydantic import BaseModel, Field, EmailStr
from typing import List, Optional
import uuid
from datetime import datetime, timezone, timedelta
import bcrypt
import jwt
from bson import ObjectId
import random

# MongoDB connection
mongo_url = os.environ['MONGO_URL']
client = AsyncIOMotorClient(mongo_url)
db = client[os.environ['DB_NAME']]

# JWT Configuration
JWT_ALGORITHM = "HS256"

def get_jwt_secret() -> str:
    return os.environ["JWT_SECRET"]

def hash_password(password: str) -> str:
    salt = bcrypt.gensalt()
    hashed = bcrypt.hashpw(password.encode("utf-8"), salt)
    return hashed.decode("utf-8")

def verify_password(plain_password: str, hashed_password: str) -> bool:
    return bcrypt.checkpw(plain_password.encode("utf-8"), hashed_password.encode("utf-8"))

def create_access_token(user_id: str, email: str) -> str:
    payload = {"sub": user_id, "email": email, "exp": datetime.now(timezone.utc) + timedelta(minutes=60), "type": "access"}
    return jwt.encode(payload, get_jwt_secret(), algorithm=JWT_ALGORITHM)

def create_refresh_token(user_id: str) -> str:
    payload = {"sub": user_id, "exp": datetime.now(timezone.utc) + timedelta(days=7), "type": "refresh"}
    return jwt.encode(payload, get_jwt_secret(), algorithm=JWT_ALGORITHM)

# Create the main app
app = FastAPI(title="Smart Farming Platform API")

# Create a router with the /api prefix
api_router = APIRouter(prefix="/api")

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# ==================== Pydantic Models ====================

class UserRegister(BaseModel):
    email: EmailStr
    password: str
    name: str
    phone: Optional[str] = None
    farm_name: Optional[str] = None
    location: Optional[str] = None

class UserLogin(BaseModel):
    email: EmailStr
    password: str

class UserUpdate(BaseModel):
    name: Optional[str] = None
    phone: Optional[str] = None
    farm_name: Optional[str] = None
    location: Optional[str] = None
    language: Optional[str] = "en"

class UserResponse(BaseModel):
    id: str
    email: str
    name: str
    phone: Optional[str] = None
    farm_name: Optional[str] = None
    location: Optional[str] = None
    language: str = "en"
    role: str = "farmer"
    created_at: datetime

class CropCreate(BaseModel):
    name: str
    variety: Optional[str] = None
    planted_date: datetime
    expected_harvest_date: Optional[datetime] = None
    field_area: float  # in acres
    location: Optional[str] = None
    notes: Optional[str] = None

class CropUpdate(BaseModel):
    name: Optional[str] = None
    variety: Optional[str] = None
    expected_harvest_date: Optional[datetime] = None
    field_area: Optional[float] = None
    location: Optional[str] = None
    notes: Optional[str] = None
    health_status: Optional[str] = None

class CropResponse(BaseModel):
    id: str
    user_id: str
    name: str
    variety: Optional[str] = None
    planted_date: datetime
    expected_harvest_date: Optional[datetime] = None
    field_area: float
    location: Optional[str] = None
    notes: Optional[str] = None
    health_status: str = "healthy"
    created_at: datetime

class AlertCreate(BaseModel):
    title: str
    message: str
    alert_type: str  # weather, crop_risk, advisory
    severity: str = "info"  # info, warning, danger

class AlertResponse(BaseModel):
    id: str
    user_id: str
    title: str
    message: str
    alert_type: str
    severity: str
    is_read: bool = False
    created_at: datetime

class YieldPredictionRequest(BaseModel):
    crop_id: str

class CropHealthRequest(BaseModel):
    crop_id: str
    symptoms: Optional[str] = None

# ==================== Auth Helpers ====================

async def get_current_user(request: Request) -> dict:
    token = request.cookies.get("access_token")
    if not token:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header[7:]
    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        payload = jwt.decode(token, get_jwt_secret(), algorithms=[JWT_ALGORITHM])
        if payload.get("type") != "access":
            raise HTTPException(status_code=401, detail="Invalid token type")
        user = await db.users.find_one({"_id": ObjectId(payload["sub"])})
        if not user:
            raise HTTPException(status_code=401, detail="User not found")
        user["id"] = str(user["_id"])
        user.pop("_id", None)
        user.pop("password_hash", None)
        return user
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")

# ==================== Auth Endpoints ====================

@api_router.post("/auth/register")
async def register(user_data: UserRegister, response: Response):
    email = user_data.email.lower()
    existing = await db.users.find_one({"email": email})
    if existing:
        raise HTTPException(status_code=400, detail="Email already registered")
    
    password_hash = hash_password(user_data.password)
    user_doc = {
        "email": email,
        "password_hash": password_hash,
        "name": user_data.name,
        "phone": user_data.phone,
        "farm_name": user_data.farm_name,
        "location": user_data.location,
        "language": "en",
        "role": "farmer",
        "created_at": datetime.now(timezone.utc)
    }
    result = await db.users.insert_one(user_doc)
    user_id = str(result.inserted_id)
    
    access_token = create_access_token(user_id, email)
    refresh_token = create_refresh_token(user_id)
    
    response.set_cookie(key="access_token", value=access_token, httponly=True, secure=False, samesite="lax", max_age=3600, path="/")
    response.set_cookie(key="refresh_token", value=refresh_token, httponly=True, secure=False, samesite="lax", max_age=604800, path="/")
    
    # Create welcome alert
    await db.alerts.insert_one({
        "user_id": user_id,
        "title": "Welcome to Smart Farming Platform",
        "message": "Start by adding your crops and monitoring their health!",
        "alert_type": "advisory",
        "severity": "info",
        "is_read": False,
        "created_at": datetime.now(timezone.utc)
    })
    
    return {
        "id": user_id,
        "email": email,
        "name": user_data.name,
        "phone": user_data.phone,
        "farm_name": user_data.farm_name,
        "location": user_data.location,
        "language": "en",
        "role": "farmer",
        "access_token": access_token
    }

@api_router.post("/auth/login")
async def login(user_data: UserLogin, response: Response):
    email = user_data.email.lower()
    user = await db.users.find_one({"email": email})
    if not user:
        raise HTTPException(status_code=401, detail="Invalid credentials")
    
    if not verify_password(user_data.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    
    user_id = str(user["_id"])
    access_token = create_access_token(user_id, email)
    refresh_token = create_refresh_token(user_id)
    
    response.set_cookie(key="access_token", value=access_token, httponly=True, secure=False, samesite="lax", max_age=3600, path="/")
    response.set_cookie(key="refresh_token", value=refresh_token, httponly=True, secure=False, samesite="lax", max_age=604800, path="/")
    
    return {
        "id": user_id,
        "email": user["email"],
        "name": user["name"],
        "phone": user.get("phone"),
        "farm_name": user.get("farm_name"),
        "location": user.get("location"),
        "language": user.get("language", "en"),
        "role": user.get("role", "farmer"),
        "access_token": access_token
    }

@api_router.post("/auth/logout")
async def logout(response: Response):
    response.delete_cookie(key="access_token", path="/")
    response.delete_cookie(key="refresh_token", path="/")
    return {"message": "Logged out successfully"}

@api_router.get("/auth/me")
async def get_me(request: Request):
    user = await get_current_user(request)
    return user

@api_router.put("/auth/profile")
async def update_profile(user_update: UserUpdate, request: Request):
    user = await get_current_user(request)
    update_data = {k: v for k, v in user_update.model_dump().items() if v is not None}
    if update_data:
        await db.users.update_one({"_id": ObjectId(user["id"])}, {"$set": update_data})
    updated_user = await db.users.find_one({"_id": ObjectId(user["id"])}, {"_id": 0, "password_hash": 0})
    updated_user["id"] = user["id"]
    return updated_user

# ==================== Crop Endpoints ====================

@api_router.post("/crops")
async def create_crop(crop_data: CropCreate, request: Request):
    user = await get_current_user(request)
    crop_doc = {
        "user_id": user["id"],
        "name": crop_data.name,
        "variety": crop_data.variety,
        "planted_date": crop_data.planted_date,
        "expected_harvest_date": crop_data.expected_harvest_date,
        "field_area": crop_data.field_area,
        "location": crop_data.location,
        "notes": crop_data.notes,
        "health_status": "healthy",
        "created_at": datetime.now(timezone.utc)
    }
    result = await db.crops.insert_one(crop_doc)
    crop_doc["id"] = str(result.inserted_id)
    crop_doc.pop("_id", None)
    return crop_doc

@api_router.get("/crops")
async def get_crops(request: Request):
    user = await get_current_user(request)
    crops = await db.crops.find({"user_id": user["id"]}).to_list(100)
    for crop in crops:
        crop["id"] = str(crop["_id"])
        crop.pop("_id", None)
    return crops

@api_router.get("/crops/{crop_id}")
async def get_crop(crop_id: str, request: Request):
    user = await get_current_user(request)
    crop = await db.crops.find_one({"_id": ObjectId(crop_id), "user_id": user["id"]})
    if not crop:
        raise HTTPException(status_code=404, detail="Crop not found")
    crop["id"] = str(crop["_id"])
    crop.pop("_id", None)
    return crop

@api_router.put("/crops/{crop_id}")
async def update_crop(crop_id: str, crop_update: CropUpdate, request: Request):
    user = await get_current_user(request)
    update_data = {k: v for k, v in crop_update.model_dump().items() if v is not None}
    if update_data:
        result = await db.crops.update_one(
            {"_id": ObjectId(crop_id), "user_id": user["id"]},
            {"$set": update_data}
        )
        if result.matched_count == 0:
            raise HTTPException(status_code=404, detail="Crop not found")
    crop = await db.crops.find_one({"_id": ObjectId(crop_id)})
    crop["id"] = str(crop["_id"])
    crop.pop("_id", None)
    return crop

@api_router.delete("/crops/{crop_id}")
async def delete_crop(crop_id: str, request: Request):
    user = await get_current_user(request)
    result = await db.crops.delete_one({"_id": ObjectId(crop_id), "user_id": user["id"]})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Crop not found")
    return {"message": "Crop deleted successfully"}

# ==================== Weather & Soil Data (Mock) ====================

@api_router.get("/weather")
async def get_weather(request: Request):
    user = await get_current_user(request)
    # Mock weather data
    weather_data = {
        "location": user.get("location", "Unknown"),
        "temperature": round(random.uniform(20, 35), 1),
        "humidity": random.randint(40, 80),
        "wind_speed": round(random.uniform(5, 25), 1),
        "precipitation_chance": random.randint(0, 100),
        "condition": random.choice(["Sunny", "Partly Cloudy", "Cloudy", "Light Rain"]),
        "uv_index": random.randint(1, 11),
        "forecast": [
            {"day": "Today", "high": random.randint(28, 35), "low": random.randint(18, 25), "condition": "Sunny"},
            {"day": "Tomorrow", "high": random.randint(28, 35), "low": random.randint(18, 25), "condition": "Partly Cloudy"},
            {"day": "Day 3", "high": random.randint(28, 35), "low": random.randint(18, 25), "condition": "Cloudy"},
            {"day": "Day 4", "high": random.randint(28, 35), "low": random.randint(18, 25), "condition": "Light Rain"},
            {"day": "Day 5", "high": random.randint(28, 35), "low": random.randint(18, 25), "condition": "Sunny"},
        ],
        "updated_at": datetime.now(timezone.utc).isoformat()
    }
    return weather_data

@api_router.get("/soil")
async def get_soil_data(request: Request):
    user = await get_current_user(request)
    # Mock soil data
    soil_data = {
        "ph_level": round(random.uniform(5.5, 7.5), 1),
        "nitrogen": round(random.uniform(20, 80), 1),
        "phosphorus": round(random.uniform(15, 60), 1),
        "potassium": round(random.uniform(100, 300), 1),
        "organic_matter": round(random.uniform(2, 6), 1),
        "moisture": round(random.uniform(20, 60), 1),
        "soil_type": random.choice(["Loamy", "Sandy", "Clay", "Silt"]),
        "health_score": random.randint(60, 95),
        "recommendations": [
            "Consider adding organic compost to improve soil structure",
            "Monitor nitrogen levels closely for optimal crop growth",
            "Ensure proper drainage to prevent waterlogging"
        ],
        "updated_at": datetime.now(timezone.utc).isoformat()
    }
    return soil_data

# ==================== Market Prices (Mock) ====================

@api_router.get("/market-prices")
async def get_market_prices(request: Request):
    await get_current_user(request)
    # Mock market prices data
    crops_prices = [
        {"crop": "Wheat", "price": round(random.uniform(1800, 2200), 2), "unit": "per quintal", "change": round(random.uniform(-5, 5), 2), "market": "Delhi Mandi"},
        {"crop": "Rice", "price": round(random.uniform(2500, 3200), 2), "unit": "per quintal", "change": round(random.uniform(-5, 5), 2), "market": "Mumbai APMC"},
        {"crop": "Maize", "price": round(random.uniform(1500, 1900), 2), "unit": "per quintal", "change": round(random.uniform(-5, 5), 2), "market": "Pune Market"},
        {"crop": "Cotton", "price": round(random.uniform(5500, 6500), 2), "unit": "per quintal", "change": round(random.uniform(-5, 5), 2), "market": "Gujarat Mandi"},
        {"crop": "Soybean", "price": round(random.uniform(3800, 4500), 2), "unit": "per quintal", "change": round(random.uniform(-5, 5), 2), "market": "MP Mandi"},
        {"crop": "Potato", "price": round(random.uniform(800, 1200), 2), "unit": "per quintal", "change": round(random.uniform(-5, 5), 2), "market": "UP Mandi"},
        {"crop": "Tomato", "price": round(random.uniform(1500, 2500), 2), "unit": "per quintal", "change": round(random.uniform(-5, 5), 2), "market": "Karnataka APMC"},
        {"crop": "Onion", "price": round(random.uniform(1000, 1800), 2), "unit": "per quintal", "change": round(random.uniform(-5, 5), 2), "market": "Nashik Mandi"},
    ]
    return {
        "prices": crops_prices,
        "updated_at": datetime.now(timezone.utc).isoformat()
    }

# ==================== Alerts & Notifications ====================

@api_router.get("/alerts")
async def get_alerts(request: Request):
    user = await get_current_user(request)
    alerts = await db.alerts.find({"user_id": user["id"]}).sort("created_at", -1).to_list(50)
    for alert in alerts:
        alert["id"] = str(alert["_id"])
        alert.pop("_id", None)
    return alerts

@api_router.put("/alerts/{alert_id}/read")
async def mark_alert_read(alert_id: str, request: Request):
    user = await get_current_user(request)
    result = await db.alerts.update_one(
        {"_id": ObjectId(alert_id), "user_id": user["id"]},
        {"$set": {"is_read": True}}
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Alert not found")
    return {"message": "Alert marked as read"}

@api_router.delete("/alerts/{alert_id}")
async def delete_alert(alert_id: str, request: Request):
    user = await get_current_user(request)
    result = await db.alerts.delete_one({"_id": ObjectId(alert_id), "user_id": user["id"]})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Alert not found")
    return {"message": "Alert deleted successfully"}

# ==================== AI-Powered Features ====================

@api_router.post("/ai/yield-prediction")
async def predict_yield(prediction_req: YieldPredictionRequest, request: Request):
    user = await get_current_user(request)
    crop = await db.crops.find_one({"_id": ObjectId(prediction_req.crop_id), "user_id": user["id"]})
    if not crop:
        raise HTTPException(status_code=404, detail="Crop not found")
    
    try:
        from emergentintegrations.llm.chat import LlmChat, UserMessage
        
        chat = LlmChat(
            api_key=os.environ.get("EMERGENT_LLM_KEY"),
            session_id=f"yield-{prediction_req.crop_id}-{datetime.now().timestamp()}",
            system_message="You are an agricultural expert AI assistant. Provide yield predictions and farming advice based on crop data. Be concise and practical."
        ).with_model("openai", "gpt-5.2")
        
        prompt = f"""Based on the following crop data, provide a yield prediction and farming recommendations:
        
Crop: {crop['name']}
Variety: {crop.get('variety', 'Standard')}
Field Area: {crop['field_area']} acres
Planted Date: {crop['planted_date']}
Expected Harvest: {crop.get('expected_harvest_date', 'Not set')}
Current Health Status: {crop.get('health_status', 'Unknown')}
Location: {crop.get('location', 'Not specified')}

Please provide:
1. Estimated yield (in quintals)
2. Confidence level (low/medium/high)
3. Key factors affecting yield
4. Top 3 recommendations to maximize yield

Format your response as a structured analysis."""
        
        user_message = UserMessage(text=prompt)
        response = await chat.send_message(user_message)
        
        # Save prediction to database
        prediction_doc = {
            "user_id": user["id"],
            "crop_id": prediction_req.crop_id,
            "prediction_text": response,
            "created_at": datetime.now(timezone.utc)
        }
        await db.predictions.insert_one(prediction_doc)
        
        return {
            "crop_name": crop["name"],
            "field_area": crop["field_area"],
            "prediction": response,
            "generated_at": datetime.now(timezone.utc).isoformat()
        }
    except Exception as e:
        logger.error(f"AI prediction error: {str(e)}")
        # Fallback mock prediction
        estimated_yield = round(crop['field_area'] * random.uniform(15, 25), 1)
        return {
            "crop_name": crop["name"],
            "field_area": crop["field_area"],
            "prediction": f"Estimated yield: {estimated_yield} quintals\nConfidence: Medium\n\nKey factors:\n- Current weather conditions\n- Soil health\n- Planting timing\n\nRecommendations:\n1. Monitor soil moisture levels regularly\n2. Apply balanced fertilizers based on soil test\n3. Implement pest management practices",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "is_mock": True
        }

@api_router.post("/ai/crop-health")
async def analyze_crop_health(health_req: CropHealthRequest, request: Request):
    user = await get_current_user(request)
    crop = await db.crops.find_one({"_id": ObjectId(health_req.crop_id), "user_id": user["id"]})
    if not crop:
        raise HTTPException(status_code=404, detail="Crop not found")
    
    try:
        from emergentintegrations.llm.chat import LlmChat, UserMessage
        
        chat = LlmChat(
            api_key=os.environ.get("EMERGENT_LLM_KEY"),
            session_id=f"health-{health_req.crop_id}-{datetime.now().timestamp()}",
            system_message="You are an agricultural expert AI specializing in crop health diagnosis. Provide detailed analysis and actionable recommendations."
        ).with_model("openai", "gpt-5.2")
        
        prompt = f"""Analyze the health of this crop and provide recommendations:

Crop: {crop['name']}
Variety: {crop.get('variety', 'Standard')}
Current Health Status: {crop.get('health_status', 'Unknown')}
Planted Date: {crop['planted_date']}
Location: {crop.get('location', 'Not specified')}
Symptoms/Observations: {health_req.symptoms or 'No specific symptoms reported'}

Please provide:
1. Health assessment (Excellent/Good/Fair/Poor)
2. Potential issues detected
3. Immediate actions required
4. Preventive measures
5. Recommended treatments if any issues found

Format as a structured health report."""
        
        user_message = UserMessage(text=prompt)
        response = await chat.send_message(user_message)
        
        return {
            "crop_name": crop["name"],
            "analysis": response,
            "analyzed_at": datetime.now(timezone.utc).isoformat()
        }
    except Exception as e:
        logger.error(f"AI health analysis error: {str(e)}")
        # Fallback mock analysis
        health_status = random.choice(["Excellent", "Good", "Fair"])
        return {
            "crop_name": crop["name"],
            "analysis": f"Health Assessment: {health_status}\n\nObservations:\n- Crop appears to be in {health_status.lower()} condition\n- No major pest infestations detected\n- Growth pattern is normal for this stage\n\nRecommendations:\n1. Continue regular watering schedule\n2. Monitor for early signs of disease\n3. Apply foliar spray for nutrient boost\n4. Ensure adequate spacing for airflow",
            "analyzed_at": datetime.now(timezone.utc).isoformat(),
            "is_mock": True
        }

# ==================== Dashboard Stats ====================

@api_router.get("/dashboard/stats")
async def get_dashboard_stats(request: Request):
    user = await get_current_user(request)
    
    # Get counts
    crops_count = await db.crops.count_documents({"user_id": user["id"]})
    alerts_count = await db.alerts.count_documents({"user_id": user["id"], "is_read": False})
    predictions_count = await db.predictions.count_documents({"user_id": user["id"]})
    
    # Calculate total field area
    crops = await db.crops.find({"user_id": user["id"]}).to_list(100)
    total_area = sum(crop.get("field_area", 0) for crop in crops)
    
    # Health distribution
    health_distribution = {"healthy": 0, "at_risk": 0, "critical": 0}
    for crop in crops:
        status = crop.get("health_status", "healthy")
        if status in health_distribution:
            health_distribution[status] += 1
        else:
            health_distribution["healthy"] += 1
    
    return {
        "total_crops": crops_count,
        "total_field_area": round(total_area, 2),
        "unread_alerts": alerts_count,
        "predictions_made": predictions_count,
        "health_distribution": health_distribution,
        "recent_activity": [
            {"action": "Crop health analyzed", "time": "2 hours ago"},
            {"action": "Yield prediction generated", "time": "5 hours ago"},
            {"action": "New alert received", "time": "1 day ago"},
        ]
    }

# ==================== Root & Health ====================

@api_router.get("/")
async def root():
    return {"message": "Smart Farming Platform API", "version": "1.0.0"}

@api_router.get("/health")
async def health_check():
    return {"status": "healthy", "timestamp": datetime.now(timezone.utc).isoformat()}

# Include the router in the main app
app.include_router(api_router)

# CORS Configuration
app.add_middleware(
    CORSMiddleware,
    allow_origins=[os.environ.get("FRONTEND_URL", "http://localhost:3000")],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Startup event
@app.on_event("startup")
async def startup_event():
    # Create indexes
    await db.users.create_index("email", unique=True)
    await db.crops.create_index("user_id")
    await db.alerts.create_index("user_id")
    await db.predictions.create_index("user_id")
    
    # Seed admin user
    admin_email = os.environ.get("ADMIN_EMAIL", "admin@smartfarm.com")
    admin_password = os.environ.get("ADMIN_PASSWORD", "admin123")
    existing = await db.users.find_one({"email": admin_email})
    if existing is None:
        hashed = hash_password(admin_password)
        await db.users.insert_one({
            "email": admin_email,
            "password_hash": hashed,
            "name": "Admin",
            "role": "admin",
            "language": "en",
            "created_at": datetime.now(timezone.utc)
        })
        logger.info(f"Admin user created: {admin_email}")
    elif not verify_password(admin_password, existing["password_hash"]):
        await db.users.update_one({"email": admin_email}, {"$set": {"password_hash": hash_password(admin_password)}})
        logger.info(f"Admin password updated: {admin_email}")
    
    # Write test credentials
    Path("/app/memory").mkdir(exist_ok=True)
    with open("/app/memory/test_credentials.md", "w") as f:
        f.write(f"# Test Credentials\n\n")
        f.write(f"## Admin Account\n")
        f.write(f"- Email: {admin_email}\n")
        f.write(f"- Password: {admin_password}\n")
        f.write(f"- Role: admin\n\n")
        f.write(f"## Auth Endpoints\n")
        f.write(f"- POST /api/auth/register\n")
        f.write(f"- POST /api/auth/login\n")
        f.write(f"- POST /api/auth/logout\n")
        f.write(f"- GET /api/auth/me\n")

@app.on_event("shutdown")
async def shutdown_db_client():
    client.close()
