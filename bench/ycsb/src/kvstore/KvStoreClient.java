package kvstore;

import java.io.IOException;
import java.net.URI;
import java.net.URLEncoder;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Iterator;
import java.util.Map;
import java.util.Properties;
import java.util.Set;
import java.util.Vector;

import org.codehaus.jackson.JsonNode;
import org.codehaus.jackson.map.ObjectMapper;
import org.codehaus.jackson.node.ObjectNode;

import site.ycsb.ByteIterator;
import site.ycsb.DB;
import site.ycsb.DBException;
import site.ycsb.Status;
import site.ycsb.StringByteIterator;

/**
 * YCSB binding for our KV store: talks to the coordinator REST API (api/openapi.yaml).
 *
 * <p>YCSB record "user123" with fields field0..field9 is stored as
 * PUT /tables/{table}/items/user123 with body {"field0": "...", ...}.
 * The table is created on first use with partition_key "key" and no sort key.
 *
 * <p>Properties: kv.url (coordinator, default http://localhost:8080), kv.timeout_ms (default 5000).
 *
 * <p>PUT replaces the whole value, so update() is a full overwrite. Our workloads set
 * writeallfields=true, so every update carries all fields and the semantics match YCSB's.
 * scan() is not supported (no range scan across partitions): workloads A and C do not scan.
 */
public class KvStoreClient extends DB {
  private static final ObjectMapper JSON = new ObjectMapper();
  private static final Set<String> CREATED_TABLES = new HashSet<>();
  private static HttpClient http;

  private String base;
  private Duration timeout;

  @Override
  public void init() throws DBException {
    Properties p = getProperties();
    base = p.getProperty("kv.url", "http://localhost:8080").replaceAll("/+$", "");
    timeout = Duration.ofMillis(Long.parseLong(p.getProperty("kv.timeout_ms", "5000")));
    synchronized (KvStoreClient.class) {
      if (http == null) {
        // One shared client (connection pool) for all YCSB threads.
        http = HttpClient.newBuilder()
            .version(HttpClient.Version.HTTP_1_1)
            .connectTimeout(timeout)
            .build();
      }
      String table = p.getProperty("table", "usertable");
      if (CREATED_TABLES.add(table)) {
        createTable(table);
      }
    }
  }

  private void createTable(String table) throws DBException {
    String body = "{\"name\":\"" + table + "\",\"partition_key\":\"key\"}";
    try {
      HttpResponse<String> r = send(HttpRequest.newBuilder(URI.create(base + "/tables"))
          .header("content-type", "application/json")
          .POST(HttpRequest.BodyPublishers.ofString(body)));
      if (r.statusCode() != 201 && r.statusCode() != 409) {
        throw new DBException("create table " + table + ": HTTP " + r.statusCode() + " " + r.body());
      }
    } catch (IOException | InterruptedException e) {
      throw new DBException(e);
    }
  }

  private URI itemUri(String table, String key) {
    return URI.create(base + "/tables/" + table + "/items/" + URLEncoder.encode(key, StandardCharsets.UTF_8));
  }

  private HttpResponse<String> send(HttpRequest.Builder req) throws IOException, InterruptedException {
    return http.send(req.timeout(timeout).build(), HttpResponse.BodyHandlers.ofString());
  }

  private static Status fromCode(int code) {
    if (code == 200 || code == 201 || code == 204) {
      return Status.OK;
    }
    if (code == 404) {
      return Status.NOT_FOUND;
    }
    if (code == 503) {
      return Status.SERVICE_UNAVAILABLE;
    }
    return Status.ERROR;
  }

  @Override
  public Status read(String table, String key, Set<String> fields, Map<String, ByteIterator> result) {
    try {
      HttpResponse<String> r = send(HttpRequest.newBuilder(itemUri(table, key)).GET());
      if (r.statusCode() != 200) {
        return fromCode(r.statusCode());
      }
      JsonNode value = JSON.readTree(r.body()).get("value");
      Iterator<Map.Entry<String, JsonNode>> it = value.getFields();
      while (it.hasNext()) {
        Map.Entry<String, JsonNode> e = it.next();
        if (fields == null || fields.contains(e.getKey())) {
          result.put(e.getKey(), new StringByteIterator(e.getValue().asText()));
        }
      }
      return Status.OK;
    } catch (IOException | InterruptedException | RuntimeException e) {
      return Status.ERROR;
    }
  }

  private Status put(String table, String key, Map<String, ByteIterator> values) {
    try {
      ObjectNode body = JSON.createObjectNode();
      for (Map.Entry<String, ByteIterator> e : values.entrySet()) {
        body.put(e.getKey(), e.getValue().toString());
      }
      HttpResponse<String> r = send(HttpRequest.newBuilder(itemUri(table, key))
          .header("content-type", "application/json")
          .PUT(HttpRequest.BodyPublishers.ofString(JSON.writeValueAsString(body))));
      return fromCode(r.statusCode());
    } catch (IOException | InterruptedException | RuntimeException e) {
      return Status.ERROR;
    }
  }

  @Override
  public Status update(String table, String key, Map<String, ByteIterator> values) {
    return put(table, key, values);
  }

  @Override
  public Status insert(String table, String key, Map<String, ByteIterator> values) {
    return put(table, key, values);
  }

  @Override
  public Status delete(String table, String key) {
    try {
      return fromCode(send(HttpRequest.newBuilder(itemUri(table, key)).DELETE()).statusCode());
    } catch (IOException | InterruptedException e) {
      return Status.ERROR;
    }
  }

  @Override
  public Status scan(String table, String startkey, int recordcount, Set<String> fields,
                     Vector<HashMap<String, ByteIterator>> result) {
    return Status.NOT_IMPLEMENTED;
  }
}
