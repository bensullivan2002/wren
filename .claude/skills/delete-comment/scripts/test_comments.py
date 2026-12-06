#!/usr/bin/env python3
"""Self-tests for comments.py. Run: python3 test_comments.py"""

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import comments  # noqa: E402


def found(name, source):
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, name)
        with open(path, "w") as f:
            f.write(textwrap.dedent(source).lstrip("\n"))
        results, reason = comments.scan_file(path, name)
        assert reason is None, reason
        return [(c["text"], c["kind"]) for c in results], results


def texts(name, source):
    return [t for t, _ in found(name, source)[0]]


class Languages(unittest.TestCase):
    def test_js_strings_templates_regex_and_urls(self):
        got = texts("a.ts", """
            const url = "https://example.com"; // real
            const t = `a ${b /* inside expr */} // not a comment ${"}"}`;
            const re = /\\/\\/ not a comment/g;
            const d = a / b / c; // division then comment
            /** doc */
            function f() {}
        """)
        self.assertEqual(got, ["// real", "/* inside expr */", "// division then comment", "/** doc */"])

    def test_python_docstrings_hashes_and_triple_strings(self):
        found_, _ = found("a.py", '''
            """Module docstring."""
            import os  # trailing
            s = "# not a comment"
            t = """
            # not a comment either
            """
            def f():
                """Function docstring."""
                x = 1
                """Not a docstring: an expression."""
        ''')
        self.assertEqual(found_, [('"""Module docstring."""', "module-docstring"), ("# trailing", "line"),
                                  ('"""Function docstring."""', "docstring")])

    def test_shell_hash_rules_and_heredocs(self):
        got = texts("a.sh", """
            echo "${#arr[@]} $# a#b" # real
            cat <<EOF
            # inside heredoc
            EOF
            grep -c x <<< "y" # after here-string
            echo done;# tight
        """)
        self.assertEqual(got, ["# real", "# after here-string", "# tight"])

    def test_hcl_interpolation_and_heredoc(self):
        got = texts("main.tf", """
            locals {
              a = "${join(",", ["x # y"])}" # real
              b = <<-EOT
                # inside heredoc
              EOT
            }
            // slash comment
            /* block */
        """)
        self.assertEqual(got, ["# real", "// slash comment", "/* block */"])

    def test_yaml_block_scalars_are_content(self):
        got = texts("ci.yml", """
            # top
            description: |
              # text inside the scalar
              more text
            body: >-
              # folded text
            name: "a # b" # trailing
            url: http://x#frag
        """)
        self.assertEqual(got, ["# top", "# trailing"])

    def test_yaml_run_blocks_are_shell(self):
        got = texts("ci.yml", """
            steps:
              - name: Resolve
                run: |
                  set -eu
                  # shell comment
                  echo "# not a comment" "${#x}" # trailing shell
                  cat <<EOF
                  # inside heredoc
                  EOF
              - run: >
                  # folded shell comment
                  echo hi
                env:
                  NOTE: 'it''s # not a comment'
            run_name: |
              # not a run key
        """)
        self.assertEqual(got, ["# shell comment", "# trailing shell", "# folded shell comment"])

    def test_yaml_apostrophe_in_plain_scalar_is_text(self):
        got = texts("ci.yml", """
            steps:
              - name: Fetch the pull request's base branch
                # below the apostrophe
                run: echo hi
              - name: 'quoted # no'
                with: ["a # no", 'b # no'] # flow
              - name: 5" screen # inches
        """)
        self.assertEqual(got, ["# below the apostrophe", "# flow", "# inches"])

    def test_rust_nested_blocks_raw_strings_and_lifetimes(self):
        got = texts("a.rs", """
            /* outer /* inner */ still outer */
            fn f<'a>(x: &'a str) -> char { let s = r#"// no"#; '/' } // yes
            /// doc
        """)
        self.assertEqual(got, ["/* outer /* inner */ still outer */", "// yes", "/// doc"])

    def test_go_raw_strings(self):
        self.assertEqual(texts("a.go", "s := `// not\n/* not */`\n// yes\n"), ["// yes"])

    def test_sql_lua_haskell(self):
        self.assertEqual(texts("a.sql", "SELECT '--x' -- yes\n/* b */ FROM $$ -- no $$\n"), ["-- yes", "/* b */"])
        self.assertEqual(texts("a.lua", "--[==[ long ]==]\nx = '--no' -- yes\ns = [[ -- no ]]\n"),
                         ["--[==[ long ]==]", "-- yes"])
        self.assertEqual(texts("a.hs", "{- a {- nested -} -}\nx = y --> z -- yes\n"), ["{- a {- nested -} -}", "-- yes"])

    def test_html_and_astro(self):
        got = texts("a.html", """
            <p title="<!-- no -->">Don't // no</p>
            <!-- yes -->
            <script>const a = 1; // js</script>
            <style>p { color: red; } /* css */</style>
        """)
        self.assertEqual(got, ["<!-- yes -->", "// js", "/* css */"])
        got = texts("a.astro", """
            ---
            const a = 1; // front
            ---
            <p>it's {/* jsx */} fine</p>
        """)
        self.assertEqual(got, ["// front", "{/* jsx */}"])

    def test_other_families(self):
        self.assertEqual(texts("a.rb", "a << b # yes\nx = \"#{y} # no\"\n=begin\nblock\n=end\n"),
                         ["# yes", "=begin\nblock\n=end"])
        self.assertEqual(texts("a.css", "a { b: url('//x'); } /* yes */\n"), ["/* yes */"])
        self.assertEqual(texts("a.scss", "a { b: url(http://x); } // yes\n"), ["// yes"])
        self.assertEqual(texts("a.clj", "(str \\; \"; no\") ; yes\n"), ["; yes"])
        self.assertEqual(texts("a.ex", "x = ?# # yes\n"), ["# yes"])
        self.assertEqual(texts("Dockerfile", "# syntax=docker/dockerfile:1\nRUN echo a # not a comment\n"),
                         ["# syntax=docker/dockerfile:1"])
        self.assertEqual(texts("a.ps1", "<# block #>\n$a = 'x # no' # yes\n"), ["<# block #>", "# yes"])

    def test_directives_are_flagged(self):
        _, results = found("a.py", "#!/usr/bin/env python3\nimport x  # noqa: F401\n# plain\nx = 1  # pyrefly: ignore[read-only]\n")
        self.assertEqual([c["directive"] for c in results], [True, True, False, True])
        _, results = found("a.js", "/* global foo */\n// global state is bad\n// eslint-disable-next-line\n")
        self.assertEqual([c["directive"] for c in results], [True, False, True])

    def test_lines_freed(self):
        _, results = found("a.js", "// own line\nx(); // inline\n/*\n block\n*/\n")
        self.assertEqual([(c["lines_freed"], c["inline"]) for c in results], [(1, False), (0, True), (3, False)])


class Ratchet(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.cwd = os.getcwd()
        os.chdir(self.dir.name)
        for cmd in (["git", "init", "-q", "-b", "main"], ["git", "config", "user.email", "t@example.com"],
                    ["git", "config", "user.name", "t"]):
            subprocess.check_call(cmd)
        self.write("a.py", "x = 1  # one\n# two\n# two\n")
        self.git("add", ".")
        self.run_cli("baseline", "--baseline", "base.json", "--init")
        self.git("add", ".")
        self.git("commit", "-qm", "init")

    def tearDown(self):
        os.chdir(self.cwd)
        self.dir.cleanup()

    def write(self, name, content):
        with open(name, "w") as f:
            f.write(content)

    def git(self, *args):
        subprocess.check_call(["git", *args])

    def run_cli(self, *args):
        return comments.main(list(args))

    def check(self):
        return self.run_cli("check", "--baseline", "base.json", "--base-ref", "main")

    def test_unchanged_passes_and_line_shifts_are_tolerated(self):
        self.assertEqual(self.check(), 0)
        self.write("a.py", "\n\nx = 1  # one\n# two\n# two\n")
        self.assertEqual(self.check(), 0)

    def test_new_comment_fails(self):
        self.write("a.py", "x = 1  # one\n# two\n# two\n# three\n")
        self.git("add", "a.py")
        self.assertEqual(self.check(), 1)

    def test_duplicate_comments_are_distinct(self):
        self.write("a.py", "x = 1  # one\n# two\n# two\n# two\n")
        self.git("add", "a.py")
        self.assertEqual(self.check(), 1)

    def test_deletion_requires_prune_and_prune_passes(self):
        self.write("a.py", "x = 1\n# two\n# two\n")
        self.assertEqual(self.check(), 1)
        self.assertEqual(self.run_cli("baseline", "--baseline", "base.json", "--update"), 0)
        self.assertEqual(self.check(), 0)

    def test_swapping_one_comment_for_another_fails(self):
        self.write("a.py", "x = 1  # replacement\n# two\n# two\n")
        self.git("add", "a.py")
        self.assertEqual(self.check(), 1)
        self.assertEqual(self.run_cli("baseline", "--baseline", "base.json", "--update"), 1)

    def test_editing_a_later_line_of_a_comment_is_a_new_comment(self):
        self.write("a.py", "x = 1  # one\n# two\n# two\n# block\n# first\ny = 2\n")
        self.git("add", ".")
        self.run_cli("baseline", "--baseline", "base.json", "--init", "--force")
        self.git("commit", "-qam", "block")
        self.write("a.py", "x = 1  # one\n# two\n# two\n# block\n# changed\ny = 2\n")
        self.assertEqual(self.check(), 1)
        self.assertEqual(self.run_cli("baseline", "--baseline", "base.json", "--update"), 1)
        self.run_cli("baseline", "--baseline", "base.json", "--init", "--force")
        self.assertEqual(self.check(), 1)

    def test_baseline_from_before_digests_still_compares(self):
        with open("base.json") as f:
            data = json.load(f)
        for e in data["comments"]:
            e.pop("digest")
        with open("base.json", "w") as f:
            json.dump(data, f)
        self.git("commit", "-qam", "old format")
        self.assertEqual(self.run_cli("baseline", "--baseline", "base.json", "--update"), 0)
        self.assertEqual(self.check(), 0)

    def test_regenerated_baseline_cannot_authorise_new_comments(self):
        self.write("a.py", "x = 1  # one\n# two\n# two\n# sneaky\n")
        self.git("add", "a.py")
        self.assertEqual(self.run_cli("baseline", "--baseline", "base.json", "--init", "--force"), 0)
        self.assertEqual(self.check(), 1)

    def test_renamed_file_keeps_its_allowance(self):
        self.git("mv", "a.py", "b.py")
        self.run_cli("baseline", "--baseline", "base.json", "--init", "--force")
        self.assertEqual(self.check(), 0)

    def test_narrowed_scope_cannot_hide_comments(self):
        os.mkdir("site")
        os.mkdir("lambda")
        self.git("mv", "a.py", "site/a.py")
        self.run_cli("baseline", "--baseline", "base.json", "--init", "--force")
        self.git("add", ".")
        self.git("commit", "-qm", "move")
        self.write("lambda/b.py", "# hidden\n")
        self.git("add", ".")
        with open("base.json") as f:
            data = json.load(f)
        data["scope"] = ["site"]
        with open("base.json", "w") as f:
            json.dump(data, f)
        self.assertEqual(self.check(), 1)
        self.assertEqual(self.run_cli("check", "--baseline", "base.json", "--base-ref", "main", "--allow-exception-changes"), 0)
        self.assertEqual(self.run_cli("check", ".", "--baseline", "base.json", "--base-ref", "main"), 1)

    def edit_baseline(self, change):
        with open("base.json") as f:
            data = json.load(f)
        change(data)
        with open("base.json", "w") as f:
            json.dump(data, f)

    def test_only_listed_vendored_directories_are_skipped(self):
        os.mkdir("third_party")
        self.write("third_party/lib.py", "# theirs\n")
        self.git("add", ".")
        self.run_cli("baseline", "--baseline", "base.json", "--init", "--force")
        with open("base.json") as f:
            self.assertEqual(json.load(f)["vendored"], ["third_party"])
        self.git("add", ".")
        self.git("commit", "-qm", "vendor")
        self.assertEqual(self.check(), 0)
        os.makedirs("src/vendor")
        self.write("src/vendor/x.py", "# sneaky\n")
        self.git("add", ".")
        self.assertEqual(self.check(), 1)
        self.edit_baseline(lambda d: d["vendored"].append("src/vendor"))
        self.assertEqual(self.check(), 1)
        self.assertEqual(self.run_cli("check", "--baseline", "base.json", "--base-ref", "main", "--allow-exception-changes"), 0)

    def test_removing_the_vendored_list_fails(self):
        self.edit_baseline(lambda d: d.pop("vendored"))
        self.assertEqual(self.check(), 1)

    def test_baseline_without_a_vendored_list_skips_by_name(self):
        self.edit_baseline(lambda d: d.pop("vendored"))
        os.mkdir("third_party")
        self.write("third_party/lib.py", "# theirs\n")
        self.git("add", ".")
        self.git("commit", "-qm", "old format")
        self.assertEqual(self.check(), 0)
        self.edit_baseline(lambda d: d.update(vendored=["third_party"]))
        self.assertEqual(self.check(), 0)
        self.edit_baseline(lambda d: d.update(vendored=["third_party", "src"]))
        self.assertEqual(self.check(), 1)

    def test_scope_covering_the_base_scope_passes(self):
        with open("base.json") as f:
            data = json.load(f)
        data["scope"] = ["./", "a.py"]
        with open("base.json", "w") as f:
            json.dump(data, f)
        self.assertEqual(self.check(), 0)

    def test_new_exception_needs_explicit_approval(self):
        with open("base.json") as f:
            data = json.load(f)
        data["exceptions"]["patterns"].append("anything")
        with open("base.json", "w") as f:
            json.dump(data, f)
        self.assertEqual(self.check(), 1)

    def test_excepted_kind_is_exempt_and_needs_approval(self):
        self.write("b.py", '"""Why this module exists."""\nx = 1\n')
        self.git("add", "b.py")
        self.assertEqual(self.check(), 1)
        with open("base.json") as f:
            data = json.load(f)
        data["exceptions"]["kinds"] = ["module-docstring"]
        with open("base.json", "w") as f:
            json.dump(data, f)
        self.assertEqual(self.check(), 1)
        self.assertEqual(self.run_cli("check", "--baseline", "base.json", "--base-ref", "main",
                                      "--allow-exception-changes"), 0)


if __name__ == "__main__":
    unittest.main(verbosity=1)
