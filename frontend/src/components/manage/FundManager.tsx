import { useState } from "react";
import {
  Card,
  Input,
  List,
  Button,
  Space,
  Tag,
  Popconfirm,
  message,
} from "antd";
import { PlusOutlined, DeleteOutlined, SearchOutlined } from "@ant-design/icons";
import {
  useFunds,
  useAddFund,
  useRemoveFund,
  useSearchFunds,
} from "../../hooks/useFunds";

export default function FundManager() {
  const [searchText, setSearchText] = useState("");
  const { data: funds } = useFunds();
  const { data: searchResults, isLoading: searching } = useSearchFunds(searchText);
  const addMutation = useAddFund();
  const removeMutation = useRemoveFund();

  const trackedCodes = new Set(funds?.map((f) => f.code) ?? []);

  const handleAdd = async (code: string) => {
    try {
      await addMutation.mutateAsync(code);
      message.success("添加成功");
    } catch {
      message.error("添加失败");
    }
  };

  const handleRemove = async (code: string) => {
    try {
      await removeMutation.mutateAsync(code);
      message.success("已移除");
    } catch {
      message.error("移除失败");
    }
  };

  return (
    <Space direction="vertical" size={16} style={{ width: "100%" }}>
      <Card title="搜索添加基金">
        <Input
          prefix={<SearchOutlined />}
          placeholder="输入基金代码或名称搜索"
          value={searchText}
          onChange={(e) => setSearchText(e.target.value)}
          allowClear
          size="large"
        />
        {searchText.length >= 2 && (
          <List
            loading={searching}
            dataSource={searchResults ?? []}
            style={{ marginTop: 12 }}
            renderItem={(item) => (
              <List.Item
                actions={[
                  trackedCodes.has(item.code) ? (
                    <Tag color="green">已追踪</Tag>
                  ) : (
                    <Button
                      type="primary"
                      icon={<PlusOutlined />}
                      size="small"
                      loading={addMutation.isPending}
                      onClick={() => handleAdd(item.code)}
                    >
                      添加
                    </Button>
                  ),
                ]}
              >
                <List.Item.Meta
                  title={`${item.code} ${item.name}`}
                  description={item.fund_type}
                />
              </List.Item>
            )}
          />
        )}
      </Card>

      <Card title="已追踪基金">
        <List
          dataSource={funds ?? []}
          locale={{ emptyText: "暂无追踪基金" }}
          renderItem={(item) => (
            <List.Item
              actions={[
                <Popconfirm
                  title="确定移除？"
                  onConfirm={() => handleRemove(item.code)}
                >
                  <Button
                    danger
                    icon={<DeleteOutlined />}
                    size="small"
                    loading={removeMutation.isPending}
                  >
                    移除
                  </Button>
                </Popconfirm>,
              ]}
            >
              <List.Item.Meta
                title={`${item.code} ${item.name}`}
                description={
                  item.estimated_nav !== null
                    ? `估值: ${item.estimated_nav.toFixed(4)}${
                        item.estimated_change_pct !== null
                          ? ` (${item.estimated_change_pct >= 0 ? "+" : ""}${item.estimated_change_pct.toFixed(2)}%)`
                          : ""
                      }`
                    : "暂无估值"
                }
              />
            </List.Item>
          )}
        />
      </Card>
    </Space>
  );
}
