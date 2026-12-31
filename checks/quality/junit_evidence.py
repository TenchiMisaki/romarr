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


class ExecutionAudit:
    """Compare each collected pytest identity with an actual passing call."""
    def __init__(self):
        """Track case identities from the current pytest session only."""
        self.collected = []
        self.deselected = []
        self.passed = []

    def pytest_collection_finish(self, session):
        """Capture the final selected test cases."""
        self.collected = [item.nodeid for item in session.items]

    def pytest_deselected(self, items):
        """Record any cases removed by pytest selection."""
        self.deselected.extend(item.nodeid for item in items)

    def pytest_runtest_logreport(self, report):
        """Record actual passing test calls, not setup or teardown."""
        if report.when == "call" and report.passed:
            self.passed.append(report.nodeid)

    def verified(self):
        """Require unique, matching inventory and passing-call identities."""
        return (bool(self.collected) and not self.deselected
                and len(set(self.collected)) == len(self.collected)
                and len(set(self.passed)) == len(self.passed)
                and set(self.collected) == set(self.passed))
