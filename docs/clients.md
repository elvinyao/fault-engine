# 让被测程序走代理

两种接法，按被测程序能改什么来选。

## 反向代理：改 base URL

被测程序有可配置的服务地址时最简单。配置里写：

```yaml
modes:
  - reverse: https://api.example.com
    port: 18001
```

然后把被测程序里的 `https://api.example.com` 换成 `http://127.0.0.1:18001`。客户端到代理是明文，代理到上游走 HTTPS，所以不用装 CA。

```bash
curl -i http://127.0.0.1:18001/v1/orders
```

一个配置可以写多个反向模式，每个上游一个端口。

## 正向代理：设代理环境变量

被测程序不方便改地址，或者要同时拦截很多域名时用。模板 `forward-http` 用 18010 端口，`forward-https` 用 18011 端口（被占用时自动换，以配置里显示的为准）。

```bash
curl -i -x http://127.0.0.1:18010 http://example.com/
curl -i -x http://127.0.0.1:18011 --cacert ca.pem https://api.example.com/v1/orders
```

大多数程序认这两个环境变量：

```bash
export HTTP_PROXY=http://127.0.0.1:18011
export HTTPS_PROXY=http://127.0.0.1:18011
export NO_PROXY=localhost,127.0.0.1
```

拦截 HTTPS 时，被测程序必须信任代理的 CA，否则会报证书错误。

## 下载和信任 CA

CA 在界面「配置」页可以下载，也可以直接取：

```bash
curl -o ca.pem http://127.0.0.1:8000/ca.pem
curl -o ca.cer http://127.0.0.1:8000/ca.cer    # 内容和 ca.pem 相同，扩展名方便 Windows 双击导入
```

CA 存在数据目录的 `mitmproxy/` 下，删掉会重新生成，之前信任过的要重新导入。只在开发机上信任它，测试完可以删掉。

按被测程序的语言只信任这一个进程，比装到系统里影响小：

| 环境 | 设置 |
| --- | --- |
| Node.js | `NODE_EXTRA_CA_CERTS=/path/ca.pem` |
| Python requests | `REQUESTS_CA_BUNDLE=/path/ca.pem` |
| Python httpx、OpenSSL 类工具 | `SSL_CERT_FILE=/path/ca.pem` |
| curl | `--cacert /path/ca.pem` |
| Go | `SSL_CERT_FILE=/path/ca.pem`（Linux） |
| Java | 导入到一个单独的信任库，见下 |

`REQUESTS_CA_BUNDLE` 和 `SSL_CERT_FILE` 会替换默认的信任列表，这时该进程只信任代理 CA。只走代理的测试没问题；还要直连其他 HTTPS 站点时，把系统 CA 和 `ca.pem` 拼成一个文件再指过去。

Java：

```bash
cp "$JAVA_HOME/lib/security/cacerts" devtest-truststore.jks
keytool -importcert -noprompt -alias devtest -file ca.pem \
  -keystore devtest-truststore.jks -storepass changeit
java -Djavax.net.ssl.trustStore=devtest-truststore.jks -Djavax.net.ssl.trustStorePassword=changeit \
  -Dhttps.proxyHost=127.0.0.1 -Dhttps.proxyPort=18011 \
  -Dhttp.proxyHost=127.0.0.1 -Dhttp.proxyPort=18011 -jar app.jar
```

装到整个系统（浏览器等也会信任）：

- macOS：`sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain ca.pem`
- Windows（管理员 PowerShell）：`certutil -addstore root ca.cer`
- Debian、Ubuntu：`sudo cp ca.pem /usr/local/share/ca-certificates/devtest.crt && sudo update-ca-certificates`
- Fedora、RHEL：`sudo cp ca.pem /etc/pki/ca-trust/source/anchors/devtest.pem && sudo update-ca-trust`

## 只影响一个测试：scope

几个测试共用一个代理时，给规则设 `scope: header:X-Test-Run`，每个测试在请求里带不同的 `X-Test-Run` 值，计数就互不干扰。不带这个 header 的请求按 global 计数。验收时用 `--scope header:<值>` 只看自己的请求。

```bash
curl -H 'X-Test-Run: run-1' http://127.0.0.1:18001/v1/orders
```

## 在容器里运行时

compose 把 8000 和 18000–18099 端口发布在宿主机的 127.0.0.1 上，所以宿主机上的程序照常用 `127.0.0.1:<端口>`。被测程序也在 Docker 里时，把它和 devtest 放进同一个 compose 网络，地址用 `http://devtest:<端口>`。
