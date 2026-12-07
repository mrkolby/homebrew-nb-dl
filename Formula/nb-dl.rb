class NbDl < Formula
  desc "Download accessible Nasjonalbiblioteket pages from nb.no"
  homepage "https://github.com/mrkolby/homebrew-nb-dl"
  url "https://github.com/mrkolby/homebrew-nb-dl/releases/download/v0.8.0/nb-dl-0.8.0.tar.gz"
  sha256 "60ff15a6d1fa79f564a7c5b26136d7526f06218b1dfe5ced74c60353c5964a4b"
  version "0.8.0"
  license "MIT"

  depends_on "python@3.14"

  def install
    libexec.install "nb_dl"
    doc.install "README.md", "LICENSE"
    python = Formula["python@3.14"].opt_bin/"python3.14"
    bin.mkpath
    (bin/"nb-dl").write <<~SH
      #!/bin/sh
      exec "#{python}" "#{libexec}/run.py" "$@"
    SH
    (bin/"nb-dl").chmod(0755)
    (libexec/"run.py").write <<~PYTHON
      from nb_dl.cli import main

      raise SystemExit(main(version="0.8.0"))
    PYTHON
  end

  test do
    help = shell_output("#{bin}/nb-dl --help")
    assert_match "PAGES", help
    assert_match "NB_COOKIE", help
    assert_match "nb-ocr", help
    assert_match(/nb-\s*dl\.jsonl/, help)
    assert_match "Examples", help
    assert_equal "nb-dl 0.8.0\n", shell_output("#{bin}/nb-dl --version")
    assert_predicate doc/"README.md", :file?
  end
end
