#!/usr/bin/env python
"""Add the locus coeruleus FSE scans ("LC FSE T1", waves 3 and 4) to sessions already in BIDS.

Sessions converted with dcm2bids_config_v3.json / _v4.json before those configs had the LC rule do not
have the scan. This script converts only that series, with dcm2bids and an LC-only config, so no other
file in the BIDS directory is read, rewritten or reordered. Each scan is written as

    sub-<id>/ses-0<w>/anat/sub-<id>_ses-0<w>[_run-<n>]_LC.nii.gz  (+ .json)

_LC is deliberately not a BIDS suffix: BIDS apps select T1-weighted images by the suffix T1w (sMRIPrep,
fMRIPrep, MRIQC), so they ignore these files. The BIDS directory needs a .bidsignore listing them (copy
bidsignore_template) so the validator ignores them too.

The default is a dry run that only reports what would be done; add --write to convert. Existing files are
never overwritten. Folders whose name is not a VETSA ID (phantom TEST* folders) are skipped. A series
stored twice (same SeriesInstanceUID in two folders) is converted once.

  python 6_add_lc_scans.py --wave 3 4 --bids_dir <BIDS data> [--subjects 19001A ...] [--write] [--verify]

--verify compares each image with the copy in lc_marking (<lc_marking>/VETSA<w>/data/MRIPROC_<id>_v<w>_*/
LC_FSE.nii.gz): same voxels after reorientation, same values, positions within 0.01 mm.
A report CSV (one row per session) is written to --report.
"""
import argparse, csv, glob, json, os, re, shutil, subprocess, sys, tempfile

import nibabel as nib
import numpy as np
import pydicom

SERIES = 'LC FSE T1'
LC_CONFIG = {'descriptions': [{'datatype': 'anat', 'suffix': 'LC', 'criteria': {'SeriesDescription': SERIES}}]}
VETSA_ID = re.compile(r'^\d{5}[AB]$')


def lc_series(sesdir):
    """Series folders (any depth) whose SeriesDescription is exactly SERIES, ordered by SeriesNumber.
    A series stored twice (same SeriesInstanceUID in two folders, as in 21066B v3) is kept once."""
    out, seen = [], set()
    for root, dirs, files in sorted(os.walk(sesdir)):
        if not files or dirs or len(files) > 20:      # the LC series has 6-8 slices
            continue
        try:
            h = pydicom.dcmread(os.path.join(root, sorted(files)[0]), stop_before_pixels=True,
                                specific_tags=['SeriesDescription', 'SeriesNumber', 'SeriesInstanceUID'])
        except Exception:
            continue
        uid = str(h.get('SeriesInstanceUID', root))
        if str(h.get('SeriesDescription', '')) == SERIES and uid not in seen:
            seen.add(uid)
            out.append((int(h.get('SeriesNumber', 0) or 0), root, len(files)))
    return sorted(out)


def verify(new, w, sid, lc_marking):
    ref = glob.glob(os.path.join(lc_marking.format(w=w), f'MRIPROC_{sid}_v{w}_*', 'LC_FSE.nii.gz'))
    if not ref:
        return 'no lc_marking copy'
    a, b = nib.as_closest_canonical(nib.load(new)), nib.as_closest_canonical(nib.load(ref[0]))
    if a.shape != b.shape:
        return f'shape differs {a.shape} vs {b.shape}'
    dv = float(np.abs(a.get_fdata() - b.get_fdata()).max())
    da = float(np.abs(a.affine - b.affine).max())
    return 'identical' if dv == 0 and da < 0.01 else f'differs: values {dv:g}, affine {da:g}'


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--wave', type=int, nargs='+', required=True, choices=[3, 4])
    ap.add_argument('--bids_dir', required=True, help='BIDS data folder (or a test folder)')
    ap.add_argument('--subjects', nargs='*', help='VETSA IDs to do (default all)')
    ap.add_argument('--dicom_dir', default='/datapool/studies/VETSA/mri/mmps/VETSA{w}_orig/orig',
                    help='DICOM folder per wave, {w} = wave (default: %(default)s)')
    ap.add_argument('--lc_marking', default='/datapool/studies/VETSA/mri/derivatives/lc_marking/VETSA{w}/data',
                    help='lc_marking data folder per wave, for --verify (default: %(default)s)')
    ap.add_argument('--dcm2bids', default='dcm2bids', help='dcm2bids executable (default: on PATH)')
    ap.add_argument('--write', action='store_true', help='actually convert (default: dry run)')
    ap.add_argument('--verify', action='store_true', help='compare with lc_marking LC_FSE.nii.gz')
    ap.add_argument('--report', default='lc_scans_report.csv')
    a = ap.parse_args()

    rows = []
    for w in a.wave:
        for sesdir in sorted(glob.glob(os.path.join(a.dicom_dir.format(w=w), f'*_v{w}'))):
            sid = os.path.basename(sesdir).rsplit('_v', 1)[0]
            if not VETSA_ID.match(sid):          # phantom/test folders (TEST1_20160222_v3, ...)
                continue
            if a.subjects and sid not in a.subjects:
                continue
            ser = lc_series(sesdir)
            r = dict(subject=sid, wave=w, n_series=len(ser),
                     series=';'.join(f'{n}:{os.path.relpath(p, sesdir)}:{k}' for n, p, k in ser),
                     status='', files='', verify='')
            anat = os.path.join(a.bids_dir, f'sub-{sid}', f'ses-0{w}', 'anat')
            if not ser:
                r['status'] = 'no LC series'
            elif glob.glob(os.path.join(anat, f'sub-{sid}_ses-0{w}*_LC.nii.gz')):
                r['status'] = 'exists, skipped'
            elif not a.write:
                r['status'] = 'would convert' + ('' if os.path.isdir(os.path.dirname(anat)) else
                                                 ' (new subject/session folder)')
            else:
                with tempfile.TemporaryDirectory(dir=a.bids_dir if os.path.isdir(a.bids_dir) else None) as tmp:
                    cfg = os.path.join(tmp, 'lc_config.json')
                    with open(cfg, 'w') as fh:
                        json.dump(LC_CONFIG, fh)
                    out = os.path.join(tmp, 'out')
                    cmd = [a.dcm2bids, '-d', *[p for _, p, _ in ser], '-p', sid, '-s', f'0{w}',
                           '-c', cfg, '-o', out]
                    res = subprocess.run(cmd, capture_output=True, text=True)
                    got = sorted(glob.glob(os.path.join(out, f'sub-{sid}', f'ses-0{w}', 'anat', '*_LC.*')))
                    if res.returncode or not got:
                        r['status'] = f'dcm2bids failed (rc {res.returncode})'
                        print(res.stdout[-2000:], res.stderr[-2000:], file=sys.stderr)
                    else:
                        os.makedirs(anat, exist_ok=True)
                        for f in got:
                            dst = os.path.join(anat, os.path.basename(f))
                            if os.path.exists(dst):
                                raise SystemExit(f'refusing to overwrite {dst}')
                            shutil.move(f, dst)
                        r['status'] = 'converted'
                        r['files'] = ';'.join(os.path.basename(f) for f in got)
            if a.verify and r['status'] in ('converted', 'exists, skipped'):
                news = sorted(glob.glob(os.path.join(anat, f'sub-{sid}_ses-0{w}*_LC.nii.gz')))
                r['verify'] = ';'.join(f'{os.path.basename(n)}: {verify(n, w, sid, a.lc_marking)}' for n in news)
            rows.append(r)
            print(sid, w, r['status'], r['verify'])
    if not rows:
        raise SystemExit('no sessions found')
    with open(a.report, 'w', newline='') as fh:
        wr = csv.DictWriter(fh, fieldnames=list(rows[0]))
        wr.writeheader()
        wr.writerows(rows)
    print(f'{len(rows)} sessions; report: {a.report}')


if __name__ == '__main__':
    main()
