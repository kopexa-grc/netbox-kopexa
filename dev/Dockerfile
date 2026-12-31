ARG NETBOX=v4.7-5.1.2
FROM netboxcommunity/netbox:${NETBOX}
RUN /usr/local/bin/uv pip install --python /opt/netbox/venv/bin/python "kopexa>=0.4.0,<0.6"
