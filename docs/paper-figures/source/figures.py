"""Export the three editable setup diagrams as vector PDFs and portable SVGs."""
import argparse
from pathlib import Path
from framework import setup

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,default=Path(__file__).resolve().parents[1]/'figures')
    out=parser.parse_args().out
    setup(out)
    setup(out,'modes','fig2_failure_modes')
    setup(out,'lifecycle','fig_eval_lifecycle')
