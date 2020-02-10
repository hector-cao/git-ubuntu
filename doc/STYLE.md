 * Standard exception rules apply: if there's a reason to break the rule that
   applies to a specific case but not generally, break the rule. If it applies
   generally, change the policy first.

 * Follow PEP8.

 * Single quotes for strings, with one exception: double quotes for English
   prose or phrases, such as string that might be translatable, to avoid
   collisions with apostrophes (when writing as well as for the future).

 * If a line is too long, break it immediately after a (, and indent the next
   line by one extra indent only (not hanging).

 * If a method call goes to multiple lines, use one parameter per line, each
   ending in a trailing comma including the last parameter, and the closing
   bracket on a separate final line.

 * If more than a few parameters, use the keyword argument form in method calls
   so that the reader doesn't have to depend on argument ordering to understand
   the code.

 * Avoid wrapping for, if, while and similar statements across multiple lines;
   make them shorter instead (eg. by calculating things and storing the results
   in variables first, and then using those).

 * Where appropriate, consider making constants scoped within a method or
   function a keyword parameter with a default instead.

 * Subcommand modules must be leaves. No cycles in the import graphs.

 * In snapcraft.yaml, cache external dependencies on our infrastructure
   wherever possible.

 * Divide imports into three sections separated by a blank line:

   1) Standard library imports (eg. collections, time, unittest.mock).
   2) Third party library imports (eg. pytest).
   3) Project-specific imports (eg. `import gitubuntu.git_repository as
      git_repository`).

   This avoids hiding a small number of project-specific or third party
   library imports into a wall of standard library imports, giving the
   reader an immediately clearer view of the less usual entries being
   brought into the namespace.

 * Keep imports sorted. This keeps diffs cleaner.

 * Keep the test suite always passing and tests marked "xfail" always
   failing. We use CI and `xfail_strict=true` in `pytest.ini` to enforce
   this.

   If a bugfix comes with a test and the test can be arranged to work
   without its fix, then a good technique is to add the test first in an
   earlier commit, decorated with `@pytest.mark.xfail` or the
   `pytest.param`/`marks` equivalent.

   Commits that cause previously fixed tests to pass (such as bugfix
   commits with a test added previously as above) should drop the xfail
   at the same time.

   In other words, where possible we use `xfail` to keep the test suite
   informed about known problems in the source tree at commit level
   granularity.

   This helps the reviewer easily check the correctness of any tests
   being added, as well as their fixes. It also helps to keep CI "always
   green", making future bisection and other code archaeology easier.
