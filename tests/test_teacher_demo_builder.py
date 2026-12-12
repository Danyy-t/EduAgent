from scripts.build_teacher_demo import summarize_junit


def test_junit_single_testsuite_counts(tmp_path):
    report=tmp_path/"single.xml"
    report.write_text('<testsuite tests="3" failures="1" errors="0" skipped="0"/>',encoding="utf-8")
    assert summarize_junit(report)=={"status":"available","tests":3,"failures":1,
        "errors":0,"skipped":0,"passed":2,"suite_count":1}


def test_junit_testsuites_aggregates_leaf_suites_without_double_count(tmp_path):
    report=tmp_path/"nested.xml"
    report.write_text('<testsuites tests="4" failures="1" errors="0" skipped="1">'
        '<testsuite tests="4" failures="1" errors="0" skipped="1">'
        '<testsuite tests="2" failures="1" errors="0" skipped="0"/>'
        '<testsuite tests="2" failures="0" errors="0" skipped="1"/>'
        '</testsuite></testsuites>',encoding="utf-8")
    assert summarize_junit(report)=={"status":"available","tests":4,"failures":1,
        "errors":0,"skipped":1,"passed":2,"suite_count":2}


def test_junit_missing_and_inconsistent_reports_are_not_zero_results(tmp_path):
    assert summarize_junit(tmp_path/"missing.xml")["status"]=="unavailable"
    bad=tmp_path/"bad.xml"
    bad.write_text('<testsuites tests="3"><testsuite tests="2"/></testsuites>',encoding="utf-8")
    result=summarize_junit(bad)
    assert result["status"]=="invalid_report" and "differs" in result["reason"]
