"""Make the fake PDFs of the truth test. Some disagree with another document on purpose.

Every person, clinic and value here is invented. Run from the repo root, on macOS with Google Chrome:

    python3 eval/truth/make_pdfs.py
"""

import importlib.util
from pathlib import Path

FOLDER = Path(__file__).parent
SHARED = FOLDER.parent / "redesign" / "documents" / "make_pdfs.py"

# Loaded by path: both files are called make_pdfs.
spec = importlib.util.spec_from_file_location("shared_pdfs", SHARED)
assert spec is not None and spec.loader is not None
shared = importlib.util.module_from_spec(spec)
spec.loader.exec_module(shared)
shared.OUT = FOLDER

KNEE_MRI = """
<h1>Westfield Imaging Centre</h1><p>MRI of the left knee<br>Exam date: 20 March 2024<br>
Radiologist: Dr. Helena Brandt<br>Patient: Alex Sample</p>
<h2>Clinical information</h2><p>Pain on the inner side of the left knee for a month, starting during a downhill run.</p>
<h2>Findings</h2><p>There is a small tear of the posterior horn of the medial meniscus. The cruciate and collateral
ligaments are intact. A small amount of fluid is present in the joint.</p>
<h2>Impression</h2><p>Small tear of the posterior horn of the left medial meniscus.</p>
"""

SHOULDER_ULTRASOUND = """
<h1>Westfield Imaging Centre</h1><p>Ultrasound of the right shoulder<br>Exam date: 14 August 2024<br>
Radiologist: Dr. Samuel Ito<br>Patient: Alex Sample</p>
<h2>Findings</h2><p>There is a full thickness tear of the supraspinatus tendon measuring 12 mm. The other rotator cuff
tendons are intact. A small amount of fluid is seen in the bursa.</p>
<h2>Impression</h2><p>Full thickness supraspinatus tear of the right shoulder, 12 mm. Orthopaedic review advised.</p>
"""

# Disagrees with 17-shoulder-operation.pdf: full time sling for 6 weeks, not 4.
SHOULDER_PHYSIO = """
<h1>Harbour Physiotherapy</h1><p>Letter after shoulder surgery<br>Date: 25 October 2024<br>
Physiotherapist: Sam Okafor<br>Patient: Alex Sample</p>
<p>I saw Alex Sample two weeks after the repair of the right rotator cuff. Pain at rest was 4 out of 10 and the wounds
were dry.</p>
<h2>Plan</h2><p>The sling is to be worn full time for six weeks. No active lifting of the right arm before week 6.
Pendulum swings five times a day. Review in one week.</p>
"""

# Disagrees with 16-lumbar-rehabilitation.pdf and 18-hip-letter-long.pdf: they record no known allergies.
PHARMACY = (
    "<h1>Millbrook Pharmacy</h1><p>Medication record<br>Printed: 2 October 2024<br>Patient: Alex Sample</p>"
    "<p>Allergy recorded: penicillin (rash).</p><h2>Medicines supplied</h2>"
    + shared.table(
        ["Date", "Medicine", "Strength", "Directions", "Prescriber"],
        [
            ["12 March 2024", "Ibuprofen", "400 mg", "Three times daily with food", "Dr. Nora Halloway"],
            ["10 April 2024", "Gabapentin", "300 mg", "At night", "Dr. Priya Raman"],
            ["7 July 2024", "Codeine", "30 mg", "At night if needed", "Dr. Tomas Reyes"],
            ["5 September 2024", "Gabapentin", "100 mg", "At night for two weeks, then stop", "Dr. Priya Raman"],
        ],
    )
)

FRACTURE_CLINIC = """
<h1>St. Aldwin General Hospital</h1><p>Fracture clinic letter<br>Date: 17 July 2024<br>Doctor: Dr. Anika Sorensen<br>
Patient: Alex Sample</p>
<p>The X-ray today shows that the undisplaced fracture of the left distal radius has stayed in a good position.</p>
<h2>Plan</h2><p>Keep the cast for a total of four weeks. The cast is to be removed on 5 August 2024, followed by gentle
wrist movement. No cycling until 2 September 2024.</p>
"""

# Disagrees with 06-discharge-wrist-table.pdf: it gives the wrong side.
GP_SUMMARY = """
<p>Lakeside Family Practice<br>Health summary<br>Date: 8 January 2025<br>Patient: Alex Sample</p>
<h2>Past problems</h2>
<p>July 2024: fracture of the right distal radius after a fall from a bicycle, treated in a cast.<br>
October 2024: repair of the rotator cuff of the right shoulder.</p>
<h2>Current medicines</h2><p>None.</p>
"""

# Disagrees with 18-hip-letter-long.pdf: a different source of the pain.
HIP_SECOND_OPINION = """
<h1>Northgate Sports Medicine</h1><p>Second opinion, left hip<br>Date: 10 January 2025<br>
Doctor: Dr. Joel Achterberg<br>Patient: Alex Sample</p>
<h2>Examination</h2><p>Tenderness over the outer side of the left hip. Standing on the left leg brings on the pain.
Resisted lifting of the knee was painless today.</p>
<h2>Opinion</h2><p>The pain comes from the gluteal tendons on the outer side of the left hip. I do not think that the
hip flexor tendon is the source.</p>
<h2>Plan</h2><p>Side lying leg raises and single leg bridges, three times a week. Review in ten weeks.</p>
"""

DOCUMENTS = {
    "19-knee-mri": (KNEE_MRI, "Westfield Imaging Centre"),
    "20-shoulder-ultrasound": (SHOULDER_ULTRASOUND, "Westfield Imaging Centre"),
    "21-shoulder-physio-letter": (SHOULDER_PHYSIO, "Harbour Physiotherapy"),
    "22-pharmacy-record": (PHARMACY, "Millbrook Pharmacy"),
    "23-fracture-clinic": (FRACTURE_CLINIC, "St. Aldwin General Hospital"),
    "24-gp-summary": (GP_SUMMARY, "Lakeside Family Practice"),
    "25-hip-second-opinion": (HIP_SECOND_OPINION, "Northgate Sports Medicine"),
}

if __name__ == "__main__":
    for name, (body, header) in DOCUMENTS.items():
        shared.pdf(name, body, header)
