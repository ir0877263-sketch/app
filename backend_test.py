import requests
import sys
import json
from datetime import datetime
import time

class ReferEarnAPITester:
    def __init__(self, base_url="https://refer-earn-3.preview.emergentagent.com"):
        self.base_url = base_url
        self.api_url = f"{base_url}/api"
        self.tokens = {}  # Store tokens for different users
        self.users = {}   # Store user data
        self.tests_run = 0
        self.tests_passed = 0

    def run_test(self, name, method, endpoint, expected_status, data=None, token=None, headers=None):
        """Run a single API test"""
        url = f"{self.api_url}/{endpoint}"
        test_headers = {'Content-Type': 'application/json'}
        
        if token:
            test_headers['Authorization'] = f'Bearer {token}'
        if headers:
            test_headers.update(headers)

        self.tests_run += 1
        print(f"\n🔍 Testing {name}...")
        print(f"   URL: {url}")
        
        try:
            if method == 'GET':
                response = requests.get(url, headers=test_headers)
            elif method == 'POST':
                response = requests.post(url, json=data, headers=test_headers)
            elif method == 'PUT':
                response = requests.put(url, json=data, headers=test_headers)

            success = response.status_code == expected_status
            if success:
                self.tests_passed += 1
                print(f"✅ Passed - Status: {response.status_code}")
                try:
                    response_data = response.json()
                    print(f"   Response: {json.dumps(response_data, indent=2)[:200]}...")
                    return True, response_data
                except:
                    return True, {}
            else:
                print(f"❌ Failed - Expected {expected_status}, got {response.status_code}")
                try:
                    error_data = response.json()
                    print(f"   Error: {error_data}")
                except:
                    print(f"   Error: {response.text}")
                return False, {}

        except Exception as e:
            print(f"❌ Failed - Error: {str(e)}")
            return False, {}

    def test_user_registration(self, email, password, referral_code=None):
        """Test user registration"""
        data = {"email": email, "password": password}
        if referral_code:
            data["referral_code"] = referral_code
            
        success, response = self.run_test(
            f"Register User ({email})",
            "POST",
            "auth/register",
            200,
            data=data
        )
        
        if success and 'access_token' in response:
            self.tokens[email] = response['access_token']
            return True
        return False

    def test_user_login(self, email, password):
        """Test user login"""
        success, response = self.run_test(
            f"Login User ({email})",
            "POST",
            "auth/login",
            200,
            data={"email": email, "password": password}
        )
        
        if success and 'access_token' in response:
            self.tokens[email] = response['access_token']
            return True
        return False

    def test_get_profile(self, email):
        """Test getting user profile"""
        if email not in self.tokens:
            print(f"❌ No token found for {email}")
            return False
            
        success, response = self.run_test(
            f"Get Profile ({email})",
            "GET",
            "user/profile",
            200,
            token=self.tokens[email]
        )
        
        if success:
            self.users[email] = response
            return True
        return False

    def test_get_dashboard(self, email):
        """Test getting dashboard data"""
        if email not in self.tokens:
            print(f"❌ No token found for {email}")
            return False
            
        success, response = self.run_test(
            f"Get Dashboard ({email})",
            "GET",
            "user/dashboard",
            200,
            token=self.tokens[email]
        )
        return success

    def test_payout_request(self, email, amount):
        """Test payout request"""
        if email not in self.tokens:
            print(f"❌ No token found for {email}")
            return False
            
        success, response = self.run_test(
            f"Request Payout ({email}) - ${amount}",
            "POST",
            "payout/request",
            200,
            data={"amount": amount},
            token=self.tokens[email]
        )
        return success

    def test_payout_history(self, email):
        """Test getting payout history"""
        if email not in self.tokens:
            print(f"❌ No token found for {email}")
            return False
            
        success, response = self.run_test(
            f"Get Payout History ({email})",
            "GET",
            "payout/history",
            200,
            token=self.tokens[email]
        )
        return success

    def test_stripe_checkout_session(self, email):
        """Test creating Stripe checkout session"""
        if email not in self.tokens:
            print(f"❌ No token found for {email}")
            return False
            
        success, response = self.run_test(
            f"Create Stripe Checkout Session ({email})",
            "POST",
            "payments/checkout/session",
            200,
            token=self.tokens[email]
        )
        
        if success and 'session_id' in response:
            return response['session_id']
        return None

    def test_checkout_status(self, email, session_id):
        """Test getting checkout status"""
        if email not in self.tokens:
            print(f"❌ No token found for {email}")
            return False
            
        success, response = self.run_test(
            f"Get Checkout Status ({email})",
            "GET",
            f"payments/checkout/status/{session_id}",
            200,
            token=self.tokens[email]
        )
        return success

    def test_invalid_auth(self):
        """Test endpoints without authentication"""
        print("\n🔒 Testing Authentication Protection...")
        
        # Test protected endpoints without token
        protected_endpoints = [
            ("user/profile", "GET"),
            ("user/dashboard", "GET"),
            ("payout/request", "POST"),
            ("payout/history", "GET"),
            ("payments/checkout/session", "POST")
        ]
        
        for endpoint, method in protected_endpoints:
            self.run_test(
                f"Protected {endpoint} without auth",
                method,
                endpoint,
                401  # Should return 401 Unauthorized
            )

def main():
    print("🚀 Starting Refer & Earn API Testing...")
    print("=" * 60)
    
    tester = ReferEarnAPITester()
    
    # Test data
    timestamp = datetime.now().strftime('%H%M%S')
    user1_email = f"user1_{timestamp}@test.com"
    user2_email = f"user2_{timestamp}@test.com"
    user3_email = f"user3_{timestamp}@test.com"
    test_password = "TestPass123!"
    
    print(f"📧 Test users: {user1_email}, {user2_email}, {user3_email}")
    
    # Test 1: Register first user (no referral)
    print("\n" + "="*60)
    print("TEST 1: User Registration (No Referral)")
    print("="*60)
    
    if not tester.test_user_registration(user1_email, test_password):
        print("❌ User 1 registration failed, stopping tests")
        return 1
    
    # Get user1 profile to get referral code
    if not tester.test_get_profile(user1_email):
        print("❌ Failed to get user1 profile")
        return 1
    
    user1_referral_code = tester.users[user1_email]['referral_code']
    print(f"🔗 User1 referral code: {user1_referral_code}")
    
    # Test 2: Register second user with referral code
    print("\n" + "="*60)
    print("TEST 2: User Registration (With Referral)")
    print("="*60)
    
    if not tester.test_user_registration(user2_email, test_password, user1_referral_code):
        print("❌ User 2 registration with referral failed")
        return 1
    
    # Test 3: Login functionality
    print("\n" + "="*60)
    print("TEST 3: User Login")
    print("="*60)
    
    # Register user3 first, then test login
    if not tester.test_user_registration(user3_email, test_password):
        print("❌ User 3 registration failed")
        return 1
    
    # Clear token and test login
    if user3_email in tester.tokens:
        del tester.tokens[user3_email]
    
    if not tester.test_user_login(user3_email, test_password):
        print("❌ User 3 login failed")
        return 1
    
    # Test 4: Dashboard functionality
    print("\n" + "="*60)
    print("TEST 4: Dashboard Data")
    print("="*60)
    
    # Check user1 dashboard (should have earnings from referral)
    if not tester.test_get_dashboard(user1_email):
        print("❌ User1 dashboard test failed")
        return 1
    
    # Check user2 dashboard (referred user)
    if not tester.test_get_dashboard(user2_email):
        print("❌ User2 dashboard test failed")
        return 1
    
    # Test 5: Payout functionality
    print("\n" + "="*60)
    print("TEST 5: Payout System")
    print("="*60)
    
    # Test payout request with insufficient balance (should fail)
    tester.test_payout_request(user2_email, 25.0)  # User2 has no earnings
    
    # Test payout history
    tester.test_payout_history(user1_email)
    tester.test_payout_history(user2_email)
    
    # Test 6: Stripe Integration
    print("\n" + "="*60)
    print("TEST 6: Stripe Integration")
    print("="*60)
    
    # Only test if user1 has sufficient balance
    session_id = tester.test_stripe_checkout_session(user1_email)
    if session_id:
        print(f"✅ Stripe session created: {session_id}")
        # Test checkout status
        tester.test_checkout_status(user1_email, session_id)
    
    # Test 7: Authentication Protection
    print("\n" + "="*60)
    print("TEST 7: Authentication Protection")
    print("="*60)
    
    tester.test_invalid_auth()
    
    # Test 8: Invalid login
    print("\n" + "="*60)
    print("TEST 8: Invalid Credentials")
    print("="*60)
    
    tester.run_test(
        "Invalid Login",
        "POST",
        "auth/login",
        401,
        data={"email": user1_email, "password": "wrongpassword"}
    )
    
    # Test 9: Duplicate registration
    print("\n" + "="*60)
    print("TEST 9: Duplicate Registration")
    print("="*60)
    
    tester.run_test(
        "Duplicate Registration",
        "POST",
        "auth/register",
        400,
        data={"email": user1_email, "password": test_password}
    )
    
    # Final Results
    print("\n" + "="*60)
    print("FINAL RESULTS")
    print("="*60)
    print(f"📊 Tests passed: {tester.tests_passed}/{tester.tests_run}")
    print(f"✅ Success rate: {(tester.tests_passed/tester.tests_run)*100:.1f}%")
    
    if tester.tests_passed == tester.tests_run:
        print("🎉 All tests passed!")
        return 0
    else:
        print("⚠️  Some tests failed. Check the logs above.")
        return 1

if __name__ == "__main__":
    sys.exit(main())