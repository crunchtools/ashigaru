# The RT scrip's runtime for its tests ([tool.sdlc.ci.rt-scrip] in pyproject.toml): perl with the
# modules RT's scrips load (Digest::SHA, HTTP::Tiny, JSON), on the Fedora the py315 check uses.
FROM registry.fedoraproject.org/fedora:45@sha256:db14be5698ea04f1f9a4f4fb31945205a696a01f1466cf4a7e5f5a77ca3c7a82
RUN dnf -y -q install perl-interpreter perl-Test-Simple perl-Test-Harness perl-Digest-SHA perl-HTTP-Tiny \
        perl-JSON perl-File-Temp \
    && dnf clean all
