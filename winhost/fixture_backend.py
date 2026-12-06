"""Offline test entry using the real ProductionBackend with an injected snapshot."""
import argparse
import sys
from pathlib import Path
root=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(root/'native'),str(root)]
import backend_prod  # noqa: E402

parser=argparse.ArgumentParser()
parser.add_argument('--settings',required=True);parser.add_argument('--profiles',required=True);parser.add_argument('--recent',required=True)
args=parser.parse_args()
snapshot={'project_id':'fixture-project','project_name':'Fixture only','clips':[]}
backend=backend_prod.ProductionBackend(lambda:snapshot,settings_path=args.settings,profiles_path=args.profiles,recent_path=args.recent,reader_kind='injected-test')
backend_prod.serve(backend)
