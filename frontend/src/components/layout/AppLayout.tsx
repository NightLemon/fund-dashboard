import { Outlet, Link, useLocation } from "react-router-dom";
import { Layout, Menu, Grid } from "antd";
import {
  DashboardOutlined,
  SettingOutlined,
  StockOutlined,
  WalletOutlined,
} from "@ant-design/icons";

const { Header, Content } = Layout;
const { useBreakpoint } = Grid;

export default function AppLayout() {
  const { pathname } = useLocation();
  const screens = useBreakpoint();
  const isMobile = !screens.md;

  const menuItems = [
    { key: "/", icon: <DashboardOutlined />, label: <Link to="/">看板</Link> },
    {
      key: "/portfolio",
      icon: <WalletOutlined />,
      label: <Link to="/portfolio">持仓</Link>,
    },
    {
      key: "/manage",
      icon: <SettingOutlined />,
      label: <Link to="/manage">管理</Link>,
    },
  ];

  return (
    <Layout style={{ minHeight: "100vh" }}>
      <Header
        style={{
          display: "flex",
          alignItems: "center",
          gap: isMobile ? 8 : 16,
          padding: isMobile ? "0 12px" : "0 24px",
        }}
      >
        <StockOutlined style={{ color: "#fff", fontSize: 20 }} />
        {!isMobile && (
          <span style={{ color: "#fff", fontSize: 18, fontWeight: 600 }}>
            基金估值看板
          </span>
        )}
        <Menu
          theme="dark"
          mode="horizontal"
          selectedKeys={[pathname === "/" ? "/" : pathname]}
          items={menuItems}
          style={{ flex: 1, minWidth: 0 }}
          overflowedIndicator={null}
        />
      </Header>
      <Content
        style={{
          padding: isMobile ? 12 : 24,
          background: "#f5f5f5",
        }}
      >
        <Outlet />
      </Content>
    </Layout>
  );
}
