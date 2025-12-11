import os
import json
import random
import time
from datetime import datetime, timedelta
from faker import Faker
from locust import HttpUser, between, task, events, LoadTestShape, constant, tag
from locust.exception import RescheduleTask
from dotenv import load_dotenv

load_dotenv()

fake = Faker()

# ==== CONFIGURATION (adapter selon votre API) ====
API_PREFIX = os.getenv("API_PREFIX", "/api")
LOGIN_ENDPOINT = os.getenv("LOGIN_ENDPOINT", f"{API_PREFIX}/auth/login")
REGISTER_ENDPOINT = os.getenv("REGISTER_ENDPOINT", f"{API_PREFIX}/auth/register")
PATIENTS_ENDPOINT = os.getenv("PATIENTS_ENDPOINT", f"{API_PREFIX}/patients")
APPOINTMENTS_ENDPOINT = os.getenv("APPOINTMENTS_ENDPOINT", f"{API_PREFIX}/appointments")
EXTERNAL_API_ENDPOINT = os.getenv("EXTERNAL_API_ENDPOINT", f"{API_PREFIX}/external/push")
METRICS_ENDPOINT = os.getenv("METRICS_ENDPOINT", "/metrics")  # non utilisé par Locust mais utile
DEFAULT_PASSWORD = os.getenv("DEFAULT_TEST_PASSWORD", "Test1234!")

# Fonctions utilitaires
def try_parse_json(response):
    try:
        return response.json()
    except Exception:
        return {}

def auth_login(client, email, password):
    # Tente une connexion ; retourne un token ou None
    payload = {"email": email, "password": password}
    with client.post(LOGIN_ENDPOINT, json=payload, catch_response=True, timeout=30) as resp:
        if resp.status_code in (200, 201):
            data = try_parse_json(resp)
            token = data.get("access_token") or data.get("token") or data.get("accessToken")
            # supporte aussi {"token": "abc"} ou {"access_token": "..."}
            if token:
                return token
        # connexion échouée
        return None

def register_user(client, email, password, role="practitioner"):
    payload = {
        "email": email,
        "password": password,
        "first_name": fake.first_name(),
        "last_name": fake.last_name(),
        "role": role
    }
    with client.post(REGISTER_ENDPOINT, json=payload, catch_response=True, timeout=30) as resp:
        if resp.status_code in (200, 201):
            return True
    return False

def create_patient_payload():
    return {
        "first_name": fake.first_name(),
        "last_name": fake.last_name(),
        "date_of_birth": fake.date_of_birth(minimum_age=0, maximum_age=100).isoformat(),
        "gender": random.choice(["M", "F", "O"]),
        "address": fake.address(),
        "phone": fake.phone_number(),
        "email": fake.safe_email(),
        "medical_history": "None"
    }

# Classe de base incluant login auto
class BaseUser(HttpUser):
    wait_time = between(0.5, 2)

    def on_start(self):
        # chaque utilisateur obtient son email/mot de passe
        self.email = f"locust_{self.environment.runner.user_count}_{random.randint(1,100000)}@example.com"
        self.password = DEFAULT_PASSWORD
        self.token = None
        self.headers = {"Content-Type": "application/json"}
        # tentative de connexion ; sinon inscription puis connexion
        token = auth_login(self.client, self.email, self.password)
        if not token:
            # tente d’inscrire (certains API ne permettent pas l’inscription publique)
            register_user(self.client, self.email, self.password, role="practitioner")
            token = auth_login(self.client, self.email, self.password)
        if token:
            self.token = token
            self.headers.update({"Authorization": f"Bearer {self.token}"})

# 1) Connexion simultanée massive (500 praticiens en 30 secondes)
class PractitionerConcurrentLoginUser(HttpUser):

    wait_time = constant(0.01)
    host = os.getenv("TARGET_HOST", "http://localhost:8000")

    @tag('login')
    @task
    def login_burst(self):
        email = f"pract_{random.randint(1,1000000)}@example.com"
        password = DEFAULT_PASSWORD
        # tentative d’inscription (best effort), erreurs ignorées
        try:
            self.client.post(REGISTER_ENDPOINT, json={
                "email": email, "password": password,
                "first_name": fake.first_name(), "last_name": fake.last_name(),
                "role": "practitioner"
            }, timeout=10)
        except Exception:
            pass
        with self.client.post(LOGIN_ENDPOINT, json={"email": email, "password": password}, catch_response=True, timeout=20) as resp:
            if resp.status_code not in (200,201):
                resp.failure(f"Échec connexion : {resp.status_code}")

# 2) Création + mise à jour de dossiers patients (+ upload doc)
class PatientCreateUpdateUser(BaseUser):
    host = os.getenv("TARGET_HOST", "http://localhost:8000")

    @tag('create_update')
    @task(3)
    def create_and_update_patient(self):
        # Création d'un patient
        payload = create_patient_payload()
        with self.client.post(PATIENTS_ENDPOINT, json=payload, headers=self.headers, catch_response=True, timeout=30) as resp:
            if resp.status_code in (200, 201):
                data = try_parse_json(resp)
                patient_id = data.get("id") or data.get("patient_id")
                if not patient_id:
                    return
                # upload d’un petit document simulé
                files = {"file": ("report.txt", b"Test medical report content", "text/plain")}
                upload_url = f"{PATIENTS_ENDPOINT}/{patient_id}/documents"
                with self.client.post(upload_url, files=files, headers={"Authorization": f"Bearer {self.token}"}, catch_response=True, timeout=30) as up:
                    if up.status_code not in (200,201):
                        up.failure("Échec upload")
                # mise à jour historique médical
                update_payload = {"medical_history": "Mis à jour : allergie à la pénicilline"}
                with self.client.put(f"{PATIENTS_ENDPOINT}/{patient_id}", json=update_payload, headers=self.headers, catch_response=True, timeout=20) as upd:
                    if upd.status_code not in (200,204):
                        upd.failure("Échec mise à jour")
            else:
                resp.failure("Échec création patient")

# 3) Lecture massive des dossiers patients
class PatientReadHeavyUser(HttpUser):
    wait_time = between(0.01, 0.5)
    host = os.getenv("TARGET_HOST", "http://localhost:8000")

    @tag('read_heavy')
    @task
    def read_patient(self):
        # Ici on simule une recherche + lecture du détail
        with self.client.get(f"{PATIENTS_ENDPOINT}?page=1&per_page=20", timeout=10, catch_response=True) as resp:
            if resp.status_code == 200:
                data = try_parse_json(resp)
                items = data.get("items") or data.get("results") or data
                if isinstance(items, list) and len(items) > 0:
                    chosen = random.choice(items)
                    pid = chosen.get("id") or chosen.get("patient_id")
                    if pid:
                        self.client.get(f"{PATIENTS_ENDPOINT}/{pid}", timeout=10)
            else:
                resp.failure("Échec liste patients")

# 4) Test de concurrence sur la prise de rendez-vous
class AppointmentBookingUser(BaseUser):
    wait_time = between(0.1, 1)
    host = os.getenv("TARGET_HOST", "http://localhost:8000")

    @tag('appointments')
    @task(2)
    def book_appointment(self):
        # Recherche de créneaux disponibles
        with self.client.get(f"{APPOINTMENTS_ENDPOINT}/slots?from={datetime.utcnow().isoformat()}&duration_minutes=30", headers=self.headers, timeout=20, catch_response=True) as resp:
            if resp.status_code == 200:
                slots = try_parse_json(resp) or []
                if isinstance(slots, list) and slots:
                    slot = random.choice(slots)
                    slot_id = slot.get("id") or slot.get("slot_id")
                    if slot_id:
                        payload = {
                            "slot_id": slot_id,
                            "patient": {
                                "first_name": fake.first_name(),
                                "last_name": fake.last_name(),
                                "contact_phone": fake.phone_number()
                            },
                            "reason": "Consultation"
                        }
                        with self.client.post(f"{APPOINTMENTS_ENDPOINT}/book", json=payload, headers=self.headers, catch_response=True, timeout=20) as book_resp:
                            if book_resp.status_code not in (200,201):
                                if book_resp.status_code == 409:
                                    book_resp.failure("Conflit – créneau déjà pris")
                                else:
                                    book_resp.failure(f"Échec réservation {book_resp.status_code}")
            else:
                resp.failure("Échec récupération créneaux")

# 5) Appels intensifs des systèmes externes
class ExternalSystemUser(HttpUser):
    wait_time = between(0.01, 0.05)  # taux très élevé
    host = os.getenv("TARGET_HOST", "http://localhost:8000")

    @tag('external_api')
    @task
    def push_external(self):
        payload = {
            "source_system": "lab_system",
            "timestamp": datetime.utcnow().isoformat(),
            "payload": {
                "patient_id": random.randint(1000, 99999),
                "result": "OK",
                "value": random.random() * 100
            }
        }
        with self.client.post(EXTERNAL_API_ENDPOINT, json=payload, catch_response=True, timeout=10) as resp:
            if resp.status_code not in (200, 201, 202):
                resp.failure("Échec push système externe")

# 6) Montée en charge progressive : 50 → 3000 utilisateurs sur 10 minutes
class StepRampUp(LoadTestShape):

    start_users = int(os.getenv("RAMP_START", 50))
    peak_users = int(os.getenv("RAMP_PEAK", 3000))
    ramp_time = int(os.getenv("RAMP_TIME", 600))  # secondes

    def tick(self):
        run_time = self.get_run_time()
        if run_time > self.ramp_time:
            return (self.peak_users, int(self.peak_users / 10))  # spawn rate raisonnable
        # montée linéaire
        progress = run_time / float(self.ramp_time)
        current = int(self.start_users + (self.peak_users - self.start_users) * progress)
        spawn_rate = max(1, int(current / 5))
        return current, spawn_rate
