COPY desktop-requirements.txt /opt/requirements.txt
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    xvfb openbox dbus chromium at-spi2-core fonts-liberation xclip x11-utils python3-tk python3-pip python3-setuptools python3-wheel \
 && pip3 install --break-system-packages --no-cache-dir --require-hashes --no-build-isolation -r /opt/requirements.txt \
 && useradd -u 1000 -m user && useradd -u 1001 -m -d /var/lib/fixture fixture && useradd -u 1002 -m -d /var/lib/display display \
 && mkdir -p /run/desktop /etc/chromium/policies/managed \
 && echo '{"DeveloperToolsAvailability":2,"URLBlocklist":["javascript://*","view-source:*"]}' > /etc/chromium/policies/managed/skybench.json
COPY session.py page.py skybench.py bench.js browser.sh /opt/
WORKDIR /opt
CMD ["python3","-c","import session; session.SCREEN='1440x900x24'; session.WINDOW_MANAGER='openbox'; session.main()"]
