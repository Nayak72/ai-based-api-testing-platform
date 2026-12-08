#!/usr/bin/env python3
"""
Script to clear all data from MongoDB database
"""
from pymongo import MongoClient
import sys

# MongoDB connection string
MONGODB_URI = "mongodb+srv://koushiknayakau_db_user:G3UgtyXwA6yR2vWL@cluster0.acamsyq.mongodb.net"
MONGODB_DB = "api_testing"

def clear_database():
    try:
        # Connect to MongoDB
        client = MongoClient(MONGODB_URI)
        db = client[MONGODB_DB]
        
        # Get all collection names
        collections = db.list_collection_names()
        
        if not collections:
            print(f"Database '{MONGODB_DB}' is already empty or doesn't exist.")
            return
        
        print(f"Found {len(collections)} collections in database '{MONGODB_DB}':")
        for col in collections:
            print(f"  - {col}")
        
        # Confirm before deletion
        response = input("\n⚠️  Are you sure you want to DELETE ALL data? (yes/no): ")
        
        if response.lower() != 'yes':
            print("Operation cancelled.")
            return
        
        # Drop all collections
        print("\nDropping collections...")
        for collection_name in collections:
            db[collection_name].drop()
            print(f"  ✓ Dropped: {collection_name}")
        
        print(f"\n✅ Successfully cleared database '{MONGODB_DB}'")
        
    except Exception as e:
        print(f"❌ Error: {e}", file=sys.stderr)
        sys.exit(1)
    finally:
        if 'client' in locals():
            client.close()

if __name__ == "__main__":
    clear_database()
