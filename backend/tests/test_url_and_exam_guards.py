from services import sanitize_and_validate_apply_url, canonical_exam_family


def test_sanitize_repairs_truncated_schemes_and_rejects_garbage():
    assert sanitize_and_validate_apply_url("ttps://bit.ly/HiringContest2026") == "https://bit.ly/HiringContest2026"
    assert sanitize_and_validate_apply_url("tps://bit.ly/49y5Bqn") == "https://bit.ly/49y5Bqn"
    assert sanitize_and_validate_apply_url("ps://a.hirepro.in/VFQ9muAxM") == "https://a.hirepro.in/VFQ9muAxM"
    assert sanitize_and_validate_apply_url("experience & Complete the Re") is None
    assert sanitize_and_validate_apply_url(".udemy.com/3kJJ1y") is None
    assert sanitize_and_validate_apply_url("https://www.instagram.com/p/Dg1d3TBE5B7") is None


def test_exam_domain_whitelist_blocks_hallucinated_urls():
    assert sanitize_and_validate_apply_url("https://chatgpt.com/", category="Exam") is None
    assert sanitize_and_validate_apply_url("https://mail.google.com/mail", category="Exam") is None
    assert sanitize_and_validate_apply_url("https://mybarc.ucsb.edu/SIWeb/login.jsp", category="Exam") is None
    assert sanitize_and_validate_apply_url("https://barc.com/", category="Exam") is None
    assert sanitize_and_validate_apply_url("https://www.tcs.com/jp-ja/careers", category="Exam") is None
    assert sanitize_and_validate_apply_url("https://en.wikipedia.org/wiki/DRDO", category="Exam") is None

    # Legitimate Indian official exam portals pass
    assert sanitize_and_validate_apply_url("https://www.drdo.gov.in/", category="Exam") == "https://www.drdo.gov.in"
    assert sanitize_and_validate_apply_url("https://goaps.iitm.ac.in/", category="Exam") == "https://goaps.iitm.ac.in"
    assert sanitize_and_validate_apply_url("https://www.barc.gov.in/", category="Exam") == "https://www.barc.gov.in"
    assert sanitize_and_validate_apply_url("https://www.tcs.com/careers", category="Exam") == "https://www.tcs.com/careers"


def test_canonical_exam_family_groups_duplicates():
    assert canonical_exam_family("DRDO RAC / CEPTAM Official Exam Notification") == "drdo rac/ceptam"
    assert canonical_exam_family("DRDO Scientist Recruitment via RAC") == "drdo rac/ceptam"
    assert canonical_exam_family("ISRO ICRB Exam 2027") == "isro icrb"
    assert canonical_exam_family("BARC OCES (Officer Cadre Examination) 2027") == "barc oces"
    assert canonical_exam_family("TCS NQT / CodeVita Exam") == "tcs nqt/codevita"
    assert canonical_exam_family("GATE 2027 Examination (CS/IT)") == "gate"
