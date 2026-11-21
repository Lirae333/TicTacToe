# Sprint 4: Network Verification Report

Evan Lira · CS 457 · Sprint 4

## Topology

![CML topology with EL-Client1, EL-Client2, EL-R1, EL-Server and ext-conn-0](docs/images/sprint4/fig01_topology.png)

## Router EL-R1

### show ip interface brief

![EL-R1 show ip interface brief](docs/images/sprint4/fig02_r1_show_ip_int_brief.png)

### show ip route

![EL-R1 show ip route](docs/images/sprint4/fig03_r1_show_ip_route.png)

### show ip dhcp binding

![EL-R1 show ip dhcp binding and show hosts](docs/images/sprint4/fig04_r1_dhcp_binding_and_hosts.png)

## Game Server EL-Server (static IP and default gateway)

![EL-Server ip addr, ip route and resolv.conf](docs/images/sprint4/fig05_server_static_ip.png)

## EL-Client1

### DHCP lease

![EL-Client1 DHCP lease](docs/images/sprint4/fig06_client1_dhcp.png)

### ping 192.168.20.100 and nslookup -type=A server.lira.edu

![EL-Client1 ping and nslookup](docs/images/sprint4/fig07_client1_ping_nslookup.png)

## EL-Client2

### DHCP lease

![EL-Client2 DHCP lease](docs/images/sprint4/fig08_client2_dhcp.png)

### ping 192.168.20.100 and nslookup -type=A server.lira.edu

![EL-Client2 ping and nslookup](docs/images/sprint4/fig09_client2_ping_nslookup.png)

## Wireshark DNS Exchange ([sprint_4_dns_lookup.pcap](sprint_4_dns_lookup.pcap))

### DNS Standard Query (UDP port 53)

![Wireshark DNS standard query from 192.168.10.2 to 192.168.10.1 on UDP port 53](docs/images/sprint4/fig10_wireshark_dns_query.png)

### DNS Standard Response (192.168.20.100)

![Wireshark DNS standard response with answer server.lira.edu 192.168.20.100](docs/images/sprint4/fig11_wireshark_dns_response.png)
