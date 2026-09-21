import { useEffect, useState } from "react";
import { Outlet, Link, useLocation } from "react-router-dom";
import { Layout, Menu, Grid, Tag } from "antd";
import {
  DashboardOutlined,
  SettingOutlined,
  StockOutlined,
  WalletOutlined,
} from "@ant-design/icons";
import { getSnapshotMetadata, isSnapshotDataMode } from "../../api/snapshot";

const { Header, Content } = Layout;
const { useBreakpoint } = Grid;

export default function AppLayout() {
  const { pathname } = useLocation();
  const screens = useBreakpoint();
  const isMobile = !screens.md;
  const snapshotMode = isSnapshotDataMode();
  const [snapshotGeneratedAt, setSnapshotGeneratedAt] = useState<string | null>(null);

  useEffect(() => {
    if (!snapshotMode) return;
    let active = true;
    void getSnapshotMetadata().then(
      ({ generated_at }) => { if (active) setSnapshotGeneratedAt(generated_at); },
      () => { if (active) setSnapshotGeneratedAt("读取失败"); },
    );
    return () => { active = false; };
  }, [snapshotMode]);

  const menuItems = [
    { key: "/", icon: <DashboardOutlined />, label: <Link to="/">看板</Link> },
    ...(!snapshotMode ? [{
      key: "/portfolio",
      icon: <WalletOutlined />,
      label: <Link to="/portfolio">持仓</Link>,
    }, {
      key: "/manage",
      icon: <SettingOutlined />,
      label: <Link to="/manage">管理</Link>,
    }] : []),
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
        {snapshotMode && (
          <Tag color="gold" style={{ marginInlineEnd: 0, whiteSpace: "nowrap" }}>
            版本化只读快照 · 非实时 · 生成时间：{snapshotGeneratedAt ?? "加载中"}
          </Tag>
        )}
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
