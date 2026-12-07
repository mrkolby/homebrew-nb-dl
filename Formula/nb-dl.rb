class NbDl < Formula
  desc "Download accessible Nasjonalbiblioteket pages from nb.no"
  homepage "https://www.nb.no/"
  url "https://github.com/mrkolby/homebrew-nb-dl/releases/download/v0.3.6/nb-dl-0.3.6.tar.gz"
  sha256 "230a5b6353fc7dcb0a199e08938d08b5c43a3e9d4bc661a2032dabd1c73792c2"
  version "0.3.6"
  license "MIT"

  depends_on "python@3.14"

  def install
    libexec.install "nb_archive_downloader"
    doc.install "README.md", "LICENSE"
    python = Formula["python@3.14"].opt_bin/"python3.14"
    bin.mkpath
    (bin/"nb-dl").write <<~SH
      #!/bin/sh
      exec "#{python}" "#{libexec}/run.py" "$@"
    SH
    (bin/"nb-dl").chmod(0755)
    (libexec/"run.py").write <<~PYTHON
      from nb_archive_downloader.cli import nb_dl_main

      raise SystemExit(nb_dl_main(version="0.3.6"))
    PYTHON
  end

  test do
    help = shell_output("#{bin}/nb-dl --help")
    assert_match "PAGES", help
    assert_match "NB_COOKIE", help
    assert_match(/nb-\s*dl\.jsonl/, help)
    assert_match "Examples", help
    assert_equal "nb-dl 0.3.6\n", shell_output("#{bin}/nb-dl --version")
    assert_predicate doc/"README.md", :file?
  end
end
