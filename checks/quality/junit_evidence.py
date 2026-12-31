"""Validate complete, passing JUnit evidence from fork-owned targeted checks."""


def require_passing_cases(tree, expected_count=None):
    """Reject missing, duplicate, skipped, errored or unsuccessful test evidence."""
    tree = tree.getroot() if hasattr(tree, "getroot") else tree
    cases = tree.findall(".//testcase")
    suites = [tree] if tree.tag == "testsuite" else tree.findall("testsuite")
    identities = [(case.get("classname"), case.get("name")) for case in cases]
    if (not cases or not suites or any(not all(key) for key in identities)
            or len(set(identities)) != len(cases)
            or tree.tag not in {"testsuite", "testsuites"}
            or any(suite.findall("testsuite") for suite in suites)
            or sum(len(suite.findall("testcase")) for suite in suites) != len(cases)
            or any(int(suite.attrib["tests"]) != len(suite.findall("testcase")) for suite in suites)
            or any(int(suite.attrib[key]) for suite in suites
                   for key in ("failures", "errors", "skipped"))):
        raise ValueError("Incomplete or unsuccessful JUnit report")
    if any(case.find(tag) is not None for case in cases for tag in ("failure", "error", "skipped")):
        raise ValueError("JUnit case did not pass without skips")
    if expected_count is not None and len(cases) != expected_count:
        raise ValueError("Unexpected number of JUnit cases")
    return cases
