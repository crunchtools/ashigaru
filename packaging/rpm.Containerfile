# Build the ashigaru RPMs on a distro and smoke-test them in a fresh one: the
# pull-request half of .github/workflows/rpm.yml, run by sdlc ci
# ([tool.sdlc.ci.rpm-*] in pyproject.toml). Nothing is published from here.
#   podman build -f packaging/rpm.Containerfile --build-arg TARGET=fc43 .
# The build is packaging/rpmbuild-in-container.sh and the smoke test
# packaging/smoke-in-container.sh, the same scripts packaging/build.sh and
# packaging/smoke.sh run by hand. The source tarball is made here from the
# copied tree, where build.sh takes it from `git archive`.
# Each target's build root, pinned by digest so the image a check judged is the
# one it names (constitution S2); TARGET picks one, and Renovate moves the pins.
# rpm.yml builds each release on these same lines, so keep the `FROM <image>@sha256:...
# AS root-<target>` shape it reads.
# The roots come from sdlc's daily mirror of registry.fedoraproject.org/fedora
# and quay.io/centos/centos (same digests): upstream drops an old digest soon
# after a retag, which broke every pull request until the pin moved (a2570).
ARG TARGET
FROM quay.io/crunchtools/fedora:43@sha256:540a478fc25d266a6c63f13050b6dfd6232e9937c8af9025e7eb3c4e6e7d8a51 AS root-fc43
FROM quay.io/crunchtools/fedora:45@sha256:ec61e465dfe1564a25464c78f4ab08deea77f1fb21081bc9ad3b2ec0b43e5db3 AS root-fc45
FROM quay.io/crunchtools/centos:stream10@sha256:cd6f26541b81c79888f35ef10f0df31add383717774d84f3b73cec3d742f1a01 AS root-el10

FROM root-${TARGET} AS build
COPY VERSION pyproject.toml LICENSE README.md /tree/
COPY src/ /tree/src/
COPY skills/ /tree/skills/
COPY packaging/ /packaging/
RUN mkdir /out \
    && version=$(tr -d '[:space:]' < /tree/VERSION) \
    && tar -czf "/out/ashigaru-$version.tar.gz" --transform "s,^tree,ashigaru-$version," -C / tree \
    && ASHIGARU_VERSION=$version bash /packaging/rpmbuild-in-container.sh

# A fresh root, so the RPMs must stand on their own dependencies.
FROM root-${TARGET}
COPY --from=build /out/ /rpms/
COPY packaging/smoke-in-container.sh /packaging/
RUN bash /packaging/smoke-in-container.sh
