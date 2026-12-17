FROM codemotion-base:4980b80908d8
ARG VERSION
LABEL io.codemotion.experiment="claude-delegation" \
      io.codemotion.claude.version="$VERSION" \
      io.codemotion.base="v8b-4980b80908d8"
COPY --chmod=0755 claude /opt/claude-code/claude
COPY LICENSE.md /opt/claude-code/CLAUDE-LICENSE.md
