# The RT scrip's runtime for its tests ([tool.sdlc.ci.rt-scrip] in pyproject.toml): perl with the
# modules RT's scrips load (Digest::SHA, HTTP::Tiny, JSON), on the Fedora the py315 check uses.
FROM quay.io/crunchtools/fedora:45@sha256:ec61e465dfe1564a25464c78f4ab08deea77f1fb21081bc9ad3b2ec0b43e5db3
RUN dnf -y -q install perl-interpreter perl-Test-Simple perl-Test-Harness perl-Digest-SHA perl-HTTP-Tiny \
        perl-JSON perl-File-Temp \
    && dnf clean all
