import { Outlet, Link, useLocation } from "react-router-dom";
import { Layout, Menu } from "antd";
import {
  DashboardOutlined,
  SettingOutlined,
  StockOutlined,
} from "@ant-design/icons";

const { Header, Content } = Layout;

export default function AppLayout() {
  const { pathname } = useLocation();

  const menuItems = [
    { key: "/", icon: <DashboardOutlined />, label: <Link to="/">看板</Link> },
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
          gap: 16,
          padding: "0 24px",
        }}
      >
        <StockOutlined style={{ color: "#fff", fontSize: 20 }} />
        <span style={{ color: "#fff", fontSize: 18, fontWeight: 600 }}>
          基金估值看板
        </span>
        <Menu
          theme="dark"
          mode="horizontal"
          selectedKeys={[pathname === "/" ? "/" : pathname]}
          items={menuItems}
          style={{ flex: 1 }}
        />
      </Header>
      <Content style={{ padding: 24, background: "#f5f5f5" }}>
        <Outlet />
      </Content>
    </Layout>
  );
}
