#!/usr/bin/env python3
"""
Toyota Industries Engine India (TIEI) - GD Division
TPS Competency Development, Certification & Learning Management System
Live Application Entry Point
"""
import os
import sys

# Set directory paths
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BACKEND_DIR = os.path.join(BASE_DIR, 'backend')
sys.path.insert(0, BACKEND_DIR)

from app import app

if __name__ == '__main__':
    host = os.environ.get('HOST', '0.0.0.0')
    port = int(os.environ.get('PORT', 8146))
    print("=" * 70)
    print("  TOYOTA INDUSTRIES ENGINE INDIA (TIEI)")
    print("  TPS Competency Development & Learning Management System")
    print(f"  Live Application running on: http://{host}:{port}")
    print("=" * 70)
    app.run(host=host, port=port, debug=False)
