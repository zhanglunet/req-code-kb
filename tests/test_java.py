"""From the endpoints of Spring programs to their tables."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path[:0] = [os.path.join(os.path.dirname(__file__), ".."), os.path.dirname(__file__)]

from test_trace import Repo

from reqkb import chain
from reqkb.atoms import Snapshot, build_snapshot
from reqkb.cli import main
from reqkb.javaread import read_java
from reqkb.javaroutes import joined
from reqkb.javatables import read_mapper, read_settings
from reqkb.treesitter import OptionalLanguageError, load_language, parse_code

try:
    load_language("java")
    load_language("javascript")
    HAS_PARSER = True
except OptionalLanguageError:
    HAS_PARSER = False

SRC = "src/main/java/shop/"
WEB = "import org.springframework.web.bind.annotation.*;\n"
JPA = "import jakarta.persistence.*;\n"
DATA = "import org.springframework.data.jpa.repository.*;\n"
BATIS = "import org.apache.ibatis.annotations.*;\n"
PLUS = "import com.baomidou.mybatisplus.annotation.*;\nimport com.baomidou.mybatisplus.core.mapper.BaseMapper;\n" \
       "import com.baomidou.mybatisplus.extension.service.*;\nimport com.baomidou.mybatisplus.extension.service.impl.*;\n"


class Texts(unittest.TestCase):
    def test_paths(self):
        for parts, expected in ((("/api/", "users/", "{id:\\d+}"), "/api/users/{id}"), (("", "/"), "/"),
                                (("/files", "/**"), "/files/{path:path}"), (("/a/{*rest}",), "/a/{rest:path}"),
                                (("/a/*/b",), "/a/{param}/b"), (("/x/{n:[a-z]{2}}",), "/x/{n}")):
            with self.subTest(parts):
                self.assertEqual(joined(*parts), expected)
                self.assertEqual(joined(joined(*parts)), expected)

    def test_settings(self):
        self.assertEqual(read_settings("server:\n  # port\n  port: 80 # one\n  servlet:\n    context-path: '/shop'\n"
                                       "a.b: c\n---\nserver:\n  port: 90\n", "application.yml"),
                         {"server.port": "80", "server.servlet.context-path": "/shop", "a.b": "c"})
        self.assertEqual(read_settings("# x\nserver.port = 80\na:b\n", "application.properties"),
                         {"server.port": "80", "a": "b"})

    def test_a_mapper(self):
        space, found, maps = read_mapper(
            '<?xml version="1.0"?>\n<!DOCTYPE mapper>\n<mapper namespace="a.B">\n'
            '  <resultMap id="r" type="X"><collection property="y" select="ys"/></resultMap>\n'
            '  <sql id="c">id</sql>\n  <!-- <select id="old">select 1 from gone</select> -->\n'
            '  <select id="one" resultMap="r">\n    select <include refid="c"/> from t\n'
            '    <where><if test="x &gt; 1">and a &lt; #{a}</if></where>\n  </select>\n</mapper>\n', "b.xml")
        self.assertEqual((space, [(s.kind, s.name, s.line, s.end) for s in found]),
                         ("a.B", [("sql", "c", 5, 5), ("select", "one", 7, 10)]))
        self.assertEqual((found[1].results, maps), (["r"], {"r": [(4, "ys")]}))
        self.assertNotIn("gone", found[1].sql)


@unittest.skipUnless(HAS_PARSER, "install requirements-treesitter.txt")
class Chains(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "repo"
        self.root.mkdir()
        self.repo = Repo(self.root)
        self.db = str(Path(tmp.name) / "index.sqlite")

    def chains(self, files: dict[str, str]) -> dict[str, dict[str, str]]:
        """Method and path -> tables, with r, w or m and "?" if unsure. A
        name without a directory is a class of the package shop."""
        self.repo.commit("x", {name if "/" in name else f"{SRC}{name}.java":
                               text if "/" in name else f"package shop;\n{text}" for name, text in files.items()})
        build_snapshot(str(self.root), self.db, languages=["java"])
        with Snapshot(self.db) as snapshot:
            self.data = chain.build_chains(snapshot)
        return {f"{r['method']} {r['url']}": {
            name: "".join(sorted(h[0] for h in t["how"])) + ("" if t["sure"] else "?")
            for name, t in chain.tables_of(self.data, r).items()} for r in self.data["routes"]}

    def route(self, start: str) -> dict:
        return next(r for r in self.data["routes"] if f"{r['method']} {r['url']}" == start)

    def steps(self, start: str) -> dict[str, bool]:
        """What an endpoint reaches, and whether for certain."""
        return {self.data["steps"][at]["name"]: way.sure
                for at, way in chain.reach(self.data, self.route(start)).items()}

    def ask(self, *args: str) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main([*args, "--repo", str(self.root), "--db", self.db, "--language", "java"])
        return out.getvalue()

    def test_reading_a_file(self):
        parsed = parse_code(
            'package a;\nclass T<A> {\n  String s = """\n    select 1\n      x""";\n'
            '  void m(int... n) {\n    int x = 1;\n    run(x -> x, y -> { return y; });\n    x++;\n  }\n'
            '  enum E { P; void k() {} }\n  record R(int a) {}\n}\n', "java", "T.java")
        module = read_java(parsed.root, parsed.defined)
        self.assertEqual([t["name"] for t in module.types], ["T", "T.E", "T.R"])
        self.assertIn(["s", "select 1\n  x"], module.nodes)
        # The x of the lambda is not the one of the method.
        self.assertEqual([local[1] for local in module.locals], ["p", "e", "lp", "lp"])
        self.assertEqual([d[0] for d in parsed.definitions], ["T", "T.m", "T.E", "T.E.k", "T.R"])

    ORDER = {
        "App": "import org.springframework.boot.autoconfigure.SpringBootApplication;\n@SpringBootApplication class App {}\n",
        "Order": JPA + "@Entity @Table(name = \"orders\") class Order { @Id Long id; }\n",
        "Orders": DATA + "interface Orders extends JpaRepository<Order, Long> {}\n",
        "User": JPA + "@Entity @Table(name = \"users\") class User { @Id Long id; }\n",
        "Users": DATA + "interface Users extends JpaRepository<User, Long> {}\n",
        "OrderController": WEB + "@RestController class OrderController {\n  Orders orders;\n"
            "  @GetMapping(\"/orders\") Object all() { return orders.findAll(); }\n"
            "  @GetMapping(\"/open/orders\") Object open() { return orders.findAll(); }\n}\n"}

    def test_an_interceptor(self):
        found = self.chains({
            **self.ORDER,
            "LoginInterceptor": "import org.springframework.web.servlet.*;\nclass LoginInterceptor implements HandlerInterceptor {\n"
                "  Users users;\n  public boolean preHandle(Object a, Object b, Object c) { users.findAll(); return true; }\n}\n",
            "Web": "import org.springframework.web.servlet.config.annotation.*;\nimport org.springframework.context.annotation.*;\n"
                "@Configuration class Web implements WebMvcConfigurer {\n  static final String[] OPEN = {\"/open/**\", \"/x\"};\n"
                "  @Bean LoginInterceptor login() { return new LoginInterceptor(); }\n"
                "  public void addInterceptors(InterceptorRegistry registry) {\n"
                "    registry.addInterceptor(login()).addPathPatterns(\"/**\").excludePathPatterns(OPEN);\n  }\n}\n"})
        self.assertEqual(found, {"GET /orders": {"orders": "r", "users": "r"}, "GET /open/orders": {"orders": "r"}})
        found = self.chains({
            "Web": "import org.springframework.web.servlet.config.annotation.*;\nimport org.springframework.context.annotation.*;\n"
                "@Configuration class Web implements WebMvcConfigurer {\n"
                "  public void addInterceptors(InterceptorRegistry registry) {\n"
                "    registry.addInterceptor(new LoginInterceptor()).addPathPatterns(System.getenv(\"PATHS\"));\n  }\n}\n"})
        self.assertFalse(any("users" in v for v in found.values()))  # for which paths is not known

    def test_a_configuration_that_spring_does_not_make(self):
        found = self.chains({
            **self.ORDER,
            "LoginInterceptor": "import org.springframework.web.servlet.*;\nclass LoginInterceptor implements HandlerInterceptor {\n"
                "  Users users;\n  public boolean preHandle(Object a, Object b, Object c) { users.findAll(); return true; }\n}\n",
            "Web": "import org.springframework.web.servlet.config.annotation.*;\nclass Web implements WebMvcConfigurer {\n"
                "  public void addInterceptors(InterceptorRegistry r) { r.addInterceptor(new LoginInterceptor()); }\n}\n"})
        self.assertFalse(any("users" in v for v in found.values()))

    def test_values_of_parameters(self):
        web = "import org.springframework.web.servlet.config.annotation.*;\nimport org.springframework.context.annotation.*;\n" \
            "import org.springframework.web.method.support.*;\nimport java.util.*;\n@Configuration class Web implements WebMvcConfigurer {\n" \
            "  Resolver resolver;\n  public void addArgumentResolvers(List<HandlerMethodArgumentResolver> all) { %s; }\n}\n"
        resolver = "import org.springframework.web.method.support.*;\nimport org.springframework.core.MethodParameter;\n" \
            "@org.springframework.stereotype.Component class Resolver implements HandlerMethodArgumentResolver {\n  Users users;\n" \
            "  public boolean supportsParameter(MethodParameter p) { return %s; }\n" \
            "  public Object resolveArgument(MethodParameter p, Object a, Object b, Object c) { return users.findAll(); }\n}\n"
        controller = WEB + "@RestController class OrderController {\n  @GetMapping(\"/a\") void a(User user) {}\n" \
            "  @GetMapping(\"/b\") void b(@Current Admin user) {}\n  @GetMapping(\"/c\") void c(@Current String name) {}\n" \
            "  @GetMapping(\"/d\") void d(String name) {}\n}\n"
        added = web % "all.add(resolver)"
        for said, config, on in (("p.getParameterType().equals(User.class)", added, ["/a"]),
                                 ("User.class.isAssignableFrom(p.getParameterType())", added, ["/a", "/b"]),
                                 ("p.hasParameterAnnotation(Current.class)", added, ["/b", "/c"]),
                                 ("p.hasParameterAnnotation(Current.class) && p.getParameterType().equals(Admin.class)", added, ["/b"]),
                                 ("true", added, []), ("p.getParameterType().equals(User.class)", web % "", [])):
            with self.subTest(said):
                found = self.chains({**self.ORDER, "Admin": "class Admin extends User {}\n", "Current": "@interface Current {}\n",
                                     "Resolver": resolver % said, "Web": config, "OrderController": controller})
                self.assertEqual(sorted(k[4:] for k, v in found.items() if "users" in v), on)

    def test_a_service_for_every_entity(self):
        found = self.chains({
            "Thing": JPA + "@Entity class Thing {\n  @Id @TableGenerator(name = \"g\", table = \"NUMBERS\") Long id;\n}\n",
            "Things": DATA + "interface Things extends JpaRepository<Thing, Long> {}\n",
            "Base": DATA + "abstract class Base<K, E> {\n  private JpaRepository<E, K> repository;\n"
                           "  void add(E one) { repository.saveAndFlush(one); }\n  void drop(E one) { repository.delete(one); }\n}\n",
            "Service": "@org.springframework.stereotype.Service class Service extends Base<Long, Thing> {}\n",
            "Web": WEB + "@RestController class Web {\n  Service service;\n"
                         "  @PostMapping(\"/add\") void add(Thing t) { service.add(t); }\n"
                         "  @PostMapping(\"/drop\") void drop(Thing t) { service.drop(t); }\n}\n"})
        self.assertEqual({k: sorted(v) for k, v in found.items()}, {"POST /add": ["numbers", "thing"], "POST /drop": ["thing"]})

    def test_filters(self):
        filters = "import jakarta.servlet.*;\n%sclass %s implements Filter {\n  Users users;\n" \
                  "  public void doFilter(ServletRequest a, ServletResponse b, FilterChain c) { users.findAll(); }\n}\n"
        registered = "import org.springframework.boot.web.servlet.*;\nimport org.springframework.context.annotation.*;\n" \
            "@Configuration class Web {\n  @Bean FilterRegistrationBean<LoginFilter> login(Users users) {\n" \
            "    FilterRegistrationBean<LoginFilter> bean = new FilterRegistrationBean<>();\n" \
            "    bean.setFilter(new LoginFilter());\n    bean.addUrlPatterns(\"/open/*\");\n    return bean;\n  }\n}\n"
        secured = "import org.springframework.security.config.annotation.web.builders.HttpSecurity;\n" \
            "import org.springframework.context.annotation.*;\n@Configuration class Web {\n  LoginFilter login;\n" \
            "  @Bean Object chain(HttpSecurity http) { http.addFilterBefore(login, Other.class); return http.build(); }\n}\n"
        chain = "class %s {\n  LoginFilter login;\n  void configure(HttpSecurity http) { http%s; }\n}\n"
        security = secured.split("@Conf")[0]
        login = ".addFilterBefore(login, Other.class)"
        for name, more, on in (("one path", {"Web": security + chain % ("Web", '.antMatcher("/open/**")' + login)}, ["/open/orders"]),
                               ("several", {"Web": security + chain % (
                                   "Web", '.requestMatchers().antMatchers("/x", "/orders").and()' + login)}, ["/orders"]),
                               ("rules", {"Web": security + chain % (
                                   "Web", '.authorizeRequests().antMatchers("/x").permitAll().and()' + login)},
                                ["/open/orders", "/orders"]),
                               ("unknown", {"Web": security + chain % ("Web", ".securityMatcher(paths())" + login)}, []),
                               ("registered", {"Web": registered}, ["/open/orders"]),
                               ("secured", {"Web": secured}, ["/open/orders", "/orders"]),
                               ("enabled", {"Web": registered.replace("    return", "    bean.setEnabled(true);\n    return")},
                                ["/open/orders"]),
                               ("disabled", {"Web": registered.replace("    return", "    bean.setEnabled(false);\n    return")}, []),
                               ("a bean by its interface", {"Web": secured.replace(
                                   "@Bean Object chain(HttpSecurity http) { http.addFilterBefore(login, Other.class); return http.build(); }",
                                   "@Bean jakarta.servlet.Filter login() { return new LoginFilter(); }")}, ["/open/orders", "/orders"]),
                               ("nowhere", {"Web": "class Web {}\n"}, []),
                               ("first", {"Web": security + chain % ("Web", '.antMatcher("/**")' + login),
                                          "Open": security + "@org.springframework.core.annotation.Order(1) "
                                          + chain % ("Open", '.antMatcher("/open/**")')}, ["/orders"]),
                               ("last", {"Web": security + "@org.springframework.core.annotation.Order(0) "
                                         + chain % ("Web", '.antMatcher("/**")' + login)}, ["/open/orders", "/orders"]),
                               ("another", {"Web": security + chain % ("Web", login),
                                            "Open": security + chain % ("Open", '.securityMatcher("/open/**")')}, ["/orders"])):

            with self.subTest(name):
                found = self.chains({**self.ORDER, "LoginFilter": filters % ("", "LoginFilter"), **more})
                self.assertEqual(sorted(k[4:] for k, v in found.items() if "users" in v), on)

    def test_aspects(self):
        aspect = "import org.aspectj.lang.annotation.*;\nimport org.springframework.stereotype.*;\n@Aspect @Component class Log {\n" \
            "  Users users;\n  @Pointcut(\"%s\") public void cut() {}\n  @Before(\"cut()\") public void write() { users.findAll(); }\n}\n"
        controller = WEB + "@RestController class OrderController {\n  Orders orders;\n" \
            "  @Logged @GetMapping(\"/a\") public Object a() { return orders.findAll(); }\n" \
            "  @GetMapping(\"/b\") public Object b() { return orders.findAll(); }\n" \
            "  @GetMapping(\"/c/{id}\") public String c(Long id, String... more) { return this.a() + \"\"; }\n}\n"
        for cut, on in (("@annotation(shop.Logged)", ["/a"]), ("execution(public * shop.*Controller.b(..))", ["/b"]),
                        ("within(shop..*) && !@annotation(Logged)", ["/b", "/c/{id}"]), ("execution(* other..*.*(..))", []),
                        ("execution(String shop.*.*(..))", ["/c/{id}"]), ("execution(void shop.*.*(..))", []),
                        ("execution(* shop.*.*(java.lang.Long, ..))", ["/c/{id}"]),
                        ("within(shop.*Controller) && args(java.lang.Long, ..)", ["/c/{id}"]),
                        ("within(shop.*Controller) && args(String, ..)", []), ("within(shop.*Controller) && args()", ["/a", "/b"]),
                        ("within(shop.*Controller) && !args(Long, ..)", ["/a", "/b"]),
                        ("execution(* shop.*.*(Long, String...))", ["/c/{id}"]),
                        ("execution(* shop.*.*(String, ..))", []), ("execution(* shop.*Controller.*())", ["/a", "/b"]),
                        ("execution(java.util.List<String> shop.*.*(..))", []),
                        ("bean(orderController)", []), ("within(shop.OrderController)", ["/a", "/b", "/c/{id}"])):
            with self.subTest(cut):
                found = self.chains({**self.ORDER, "Logged": "public @interface Logged {}\n",
                                     "OrderController": controller, "Log": aspect % cut})
                self.assertEqual(sorted(k[4:] for k, v in found.items() if "users" in v), on)
        found = self.chains({"Log": aspect.replace("@Component ", "") % "within(shop.OrderController)"})
        self.assertFalse(any("users" in v for v in found.values()))  # not made by Spring

    def test_an_aspect_of_a_service(self):
        """Calls from outside run it, also by way of an interface; this.save() does not."""
        aspect = "import org.aspectj.lang.annotation.*;\nimport org.springframework.stereotype.*;\n@Aspect @Component class Log {\n" \
            "  Users users;\n  @Before(\"@annotation(shop.Logged)\") public void write() { users.findAll(); }\n}\n"
        found = self.chains({
            **self.ORDER, "Logged": "public @interface Logged {}\n", "Log": aspect,
            "Saving": "interface Saving { Object save(); Object all(); }\n",
            "Service": "import org.springframework.stereotype.*;\n@org.springframework.stereotype.Service "
                "class Service implements Saving {\n  Orders orders;\n"
                "  @Logged public Object save() { return orders.findAll(); }\n  public Object all() { return this.save(); }\n"
                "  public Object bare() { return save(); }\n}\n",
            "OrderController": WEB + "@RestController class OrderController {\n  Saving saving;\n  Service service;\n"
                "  @GetMapping(\"/a\") Object a() { return saving.save(); }\n  @GetMapping(\"/b\") Object b() { return saving.all(); }\n"
                "  @GetMapping(\"/c\") Object c() { return service.save(); }\n"
                "  @GetMapping(\"/d\") Object d() { return service.bare(); }\n}\n"})
        self.assertEqual({k: "users" in v for k, v in found.items()},
                         {"GET /a": True, "GET /b": False, "GET /c": True, "GET /d": False})

    def test_signing_in(self):
        users = "import org.springframework.security.core.userdetails.*;\nimport org.springframework.stereotype.*;\n" \
            "@Service class Accounts implements UserDetailsService {\n  Users users;\n" \
            "  public UserDetails loadUserByUsername(String name) { users.findAll(); return null; }\n}\n"
        controller = WEB + "import org.springframework.security.authentication.*;\n" \
            "import org.springframework.security.core.userdetails.*;\n@RestController class LoginController {\n" \
            "  AuthenticationManager manager;\n  UserDetailsService service;\n" \
            "  @PostMapping(\"/login\") Object login(Object token) { return manager.authenticate(token); }\n" \
            "  @GetMapping(\"/me\") Object me() { return service.loadUserByUsername(\"me\"); }\n}\n"
        found = self.chains({**self.ORDER, "Accounts": users, "LoginController": controller})
        self.assertEqual((found["POST /login"], found["GET /me"]), ({"users": "r"}, {"users": "r"}))

    def test_a_part_of_a_repository(self):
        found = self.chains({
            **self.ORDER,
            "More": "import java.util.*;\ninterface More { List<User> more(); }\n",
            "MoreImpl": "import java.util.*;\nclass MoreImpl implements More {\n  Users users;\n"
                "  public List<User> more() { return users.findAll(); }\n}\n",
            "Orders": DATA + "interface Orders extends JpaRepository<Order, Long>, More {\n"
                "  default Object both() { return this.more(); }\n}\n",
            "OrderController": WEB + "@RestController class OrderController {\n  Orders orders;\n"
                "  @GetMapping(\"/a\") Object a() { return orders.both(); }\n"
                "  @GetMapping(\"/b\") Object b() { return orders.more(); }\n}\n"})
        self.assertEqual({k: set(v) for k, v in found.items()}, {"GET /a": {"users"}, "GET /b": {"users"}})

    def test_settings_of_one_environment(self):
        found = self.chains({
            "src/main/resources/application-dev.yml": "api:\n  prefix: dev\n  only: dev\n",
            "src/main/resources/application.yml": "api:\n  prefix: v1\n",
            "AController": WEB + "@RestController class AController {\n  @GetMapping(\"/${api.prefix}/a\") void a() {}\n"
                "  @GetMapping(\"/${api.only}/b\") void b() {}\n}\n"})
        self.assertEqual(sorted(found), ["GET /<dynamic>/b", "GET /v1/a"])

    def test_endpoints(self):
        found = self.chains({
            "src/main/resources/application.yml": "server:\n  servlet:\n    context-path: /shop\napi:\n  v: v2\n",
            "Paths": "class Paths { static final String ITEMS = \"/items\"; }\n",
            "ItemController": WEB + "@RestController @RequestMapping(\"/${api.v}\" + Paths.ITEMS)\n"
                "public class ItemController {\n"
                "  @GetMapping public String all() { return \"\"; }\n"
                "  @GetMapping({\"/{id:\\\\d+}\", \"/by/{name}\"}) public String one() { return \"\"; }\n"
                "  @RequestMapping(value = \"/any\") public String any() { return \"\"; }\n"
                "  @RequestMapping(path = \"/two\", method = {RequestMethod.PUT, RequestMethod.POST})\n"
                "  public String two() { return \"\"; }\n"
                "  // @GetMapping(\"/gone\")\n  public String none() { return \"\"; }\n}\n",
            "BaseController": WEB + "abstract class BaseController<T> {\n"
                "  @GetMapping(\"/list\") public T list() { return load(); }\n  abstract T load();\n}\n",
            "AController": WEB + "@Controller @RequestMapping(\"/a\") class AController extends BaseController<String> {\n"
                "  String load() { return \"\"; }\n}\n",
            "src/test/java/shop/FakeController.java": "package shop;\n" + WEB
                + "@RestController class FakeController { @GetMapping(\"/fake\") String f() { return null; } }\n"})
        self.assertEqual(sorted(found), [
            "ANY /shop/v2/items/any", "GET /shop/a/list", "GET /shop/v2/items", "GET /shop/v2/items/by/{name}",
            "GET /shop/v2/items/{id}", "POST /shop/v2/items/two", "PUT /shop/v2/items/two"])
        self.assertEqual(self.steps("GET /shop/a/list"), {"BaseController.list": True, "AController.load": True})
        self.assertIsNone(self.data["incomplete"])

    def test_annotations_made_of_mappings(self):
        meta = "import org.springframework.core.annotation.AliasFor;\n" + WEB
        found = self.chains({
            "Read": meta + "@RequestMapping(method = RequestMethod.GET, path = \"/custom\")\npublic @interface Read {\n"
                "  @AliasFor(annotation = RequestMapping.class, attribute = \"path\") String[] value() default {};\n"
                "  String name() default \"\";\n}\n",
            "Api": meta + "@RestController @RequestMapping(\"/api\") public @interface Api {}\n",
            "AController": WEB + "@Api class AController {\n  @Read void a() {}\n  @Read(\"/b\") void b() {}\n"
                "  @Read(name = \"/c\") void c() {}\n  @Deprecated void d() {}\n}\n"})
        self.assertEqual([(r["method"], r["url"], r["line"]) for r in self.data["routes"]],
                         [("GET", "/api/custom", 4), ("GET", "/api/b", 5), ("GET", "/api/custom", 6)])
        self.assertEqual(len(found), 2)

    def test_literals_that_choose(self):
        found = self.chains({
            "Order": JPA + "@Entity @Table(name = \"orders\") public class Order { @Id Long id; }\n",
            "Orders": DATA + "public interface Orders extends JpaRepository<Order, Long> {\n"
                "  @Query(value = \"select o from Order o\", nativeQuery = false) List<Order> a();\n"
                "  @Query(value = \"select * from old\", nativeQuery = true) List<Order> b();\n}\n",
            "Store": "class Store {\n  JdbcTemplate jdbc;\n"
                + "".join(f"  void load({t} x) {{ jdbc.update(\"delete from t_{t}\"); }}\n"
                          for t in ("int", "long", "float", "double")) + "}\n",
            "AController": WEB + "@RestController class AController {\n  Orders orders; Store store;\n"
                "  @GetMapping(\"/a\") void a() { orders.a(); }\n  @GetMapping(\"/b\") void b() { orders.b(); }\n"
                + "".join(f"  @GetMapping(\"/{x}\") void m{n}() {{ store.load({x}); }}\n"
                          for n, x in enumerate(("1", "1L", "1.0f", "1.0", "0xF"))) + "}\n"})
        self.assertEqual({url: list(tables) for url, tables in found.items()}, {
            "GET /a": ["orders"], "GET /b": ["old"], "GET /1": ["t_int"], "GET /1L": ["t_long"],
            "GET /1.0f": ["t_float"], "GET /1.0": ["t_double"], "GET /0xF": ["t_int"]})

    def test_methods_declared_on_the_class(self):
        found = self.chains({"AController": WEB + "@RestController @RequestMapping(path = \"/a\", method = RequestMethod.POST)\n"
                             "class AController {\n  @RequestMapping(\"/x\") void x() {}\n  @GetMapping(\"/y\") void y() {}\n}\n"})
        self.assertEqual(sorted(found), ["GET /a/y", "POST /a/x", "POST /a/y"])

    def test_overloads_of_the_class_above(self):
        found = self.chains({
            "Base": "class Base {\n  JdbcTemplate jdbc;\n  void load(String x) { jdbc.update(\"delete from texts\"); }\n"
                "  void drop(String x) { jdbc.update(\"delete from above\"); }\n}\n",
            "Sub": "class Sub extends Base {\n  void load(Object x) { jdbc.update(\"delete from objects\"); }\n"
                "  void drop(String x) { jdbc.update(\"delete from below\"); }\n}\n",
            "AController": WEB + "@RestController class AController {\n  Sub sub; Base base;\n"
                "  @GetMapping(\"/a\") void a() { sub.load(\"x\"); }\n  @GetMapping(\"/b\") void b() { sub.load(new Sub()); }\n"
                "  @GetMapping(\"/c\") void c() { sub.drop(\"x\"); }\n  @GetMapping(\"/d\") void d() { base.load(\"x\"); }\n}\n"})
        self.assertEqual(found, {"GET /a": {"texts": "w"}, "GET /b": {"objects": "w"}, "GET /c": {"below": "w"},
                                 "GET /d": {"texts": "w"}})

    def test_boxing_comes_after_widening(self):
        load = "  void {}({} x) {{ jdbc.update(\"delete from {}\"); }}\n"
        found = self.chains({
            "Store": "class Store {\n  JdbcTemplate jdbc;\n" + load.format("load", "Integer", "boxes")
                + load.format("load", "long", "longs") + load.format("one", "Long", "one_box")
                + load.format("one", "Object", "one_any") + load.format("two", "Integer", "two_box") + "}\n",
            "AController": WEB + "@RestController class AController {\n  Store store;\n"
                "  @GetMapping(\"/a\") void a() { store.load(1); }\n"
                "  @GetMapping(\"/b\") void b(Integer n) { store.load(n); }\n"
                "  @GetMapping(\"/c\") void c() { store.one(1); }\n  @GetMapping(\"/d\") void d() { store.two(1); }\n}\n"})
        self.assertEqual({url: list(t) for url, t in found.items()}, {
            "GET /a": ["longs"], "GET /b": ["boxes"], "GET /c": ["one_any"], "GET /d": ["two_box"]})

    def test_sql_that_is_provided(self):
        found = self.chains({
            "Texts": "class Texts {\n  static final String T = \"orders\";\n"
                "  public String all() { return \"select * from \" + T; }\n"
                "  public static String drop() {\n    StringBuilder s = new StringBuilder(\"<script>delete from old\");\n"
                "    s.append(\"<where> x = 1</where></script>\");\n    return s.toString(); }\n}\n",
            "AMapper": BATIS + "@Mapper interface AMapper {\n"
                "  @SelectProvider(type = Texts.class, method = \"all\") List<String> all();\n"
                "  @DeleteProvider(Texts.class) void drop();\n}\n",
            "AController": WEB + "@RestController class AController {\n  AMapper mapper;\n"
                "  @GetMapping(\"/a\") void a() { mapper.all(); }\n  @DeleteMapping(\"/a\") void b() { mapper.drop(); }\n}\n"})
        self.assertEqual(found, {"GET /a": {"orders": "r"}, "DELETE /a": {"old": "w"}})

    def test_sql_that_is_replaced(self):
        found = self.chains({"AController": WEB + "@RestController class AController {\n  JdbcTemplate jdbc;\n"
            "  @GetMapping(\"/a\") Object a(boolean x) {\n    String sql = \"select * from old\";\n"
            "    if (x) sql = \"select * from new_one\";\n    sql += \" join both_ways b on 1 = 1\";\n"
            "    return jdbc.queryForList(sql); }\n"
            "  @GetMapping(\"/b\") Object b() {\n    String sql = \"select * from a\";\n"
            + "".join(f"    sql = sql + \" join t{n} on 1 = 1\";\n" for n in range(20))
            + "    return jdbc.queryForList(sql); }\n}\n"})
        self.assertEqual(set(found["GET /a"]), {"old", "new_one", "both_ways"})
        self.assertEqual(set(found["GET /b"]), {"a", *(f"t{n}" for n in range(20))})

    def test_services_and_jpa(self):
        found = self.chains({
            "Order": JPA + "@Entity @Table(name = \"orders\") public class Order {\n  @Id Long id;\n"
                "  @ManyToOne Customer buyer;\n"
                "  @OneToMany(cascade = CascadeType.ALL, mappedBy = \"order\") List<OrderLine> lines;\n"
                "  public List<OrderLine> getLines() { return lines; }\n}\n",
            "Customer": JPA + "@Entity public class Customer { @Id Long id; @ManyToOne(fetch = FetchType.LAZY) Region region; }\n",
            "Region": JPA + "@Entity public class Region { @Id Long id; String name; }\n",
            "OrderLine": JPA + "@Entity public class OrderLine { @Id Long id;\n"
                "  @ManyToOne(fetch = FetchType.LAZY) Order order; }\n",
            "OrderRepository": DATA + "public interface OrderRepository extends JpaRepository<Order, Long> {\n"
                "  List<Order> findByBuyerId(Long id);\n  long countByBuyerId(Long id);\n"
                "  @Query(\"select o from Order o join o.lines l where o.buyer.region.name = ?1\")\n"
                "  List<Order> near(String name);\n"
                "  @Modifying @Query(value = \"update orders set x = 1\", nativeQuery = true) void mark();\n}\n",
            "OrderService": "public interface OrderService { Order get(Long id); void save(Order o); int lines(Long id); }\n",
            "OrderServiceImpl": "import org.springframework.stereotype.Service;\n@Service @RequiredArgsConstructor\n"
                "public class OrderServiceImpl implements OrderService {\n  private final OrderRepository orders;\n"
                "  public Order get(Long id) { return orders.findById(id).orElseThrow(); }\n"
                "  public void save(Order o) { orders.save(o); }\n"
                "  public int lines(Long id) { return get(id).getLines().size(); }\n}\n",
            "OrderController": WEB + "@RestController public class OrderController {\n"
                "  @Autowired private OrderService service;\n  @Autowired OrderRepository orders;\n"
                "  @GetMapping(\"/{id}\") Order get(Long id) { return service.get(id); }\n"
                "  @PostMapping(\"/\") void save(Order o) { service.save(o); }\n"
                "  @GetMapping(\"/{id}/lines\") int lines(Long id) { return service.lines(id); }\n"
                "  @GetMapping(\"/count\") long count(Long id) { return orders.countByBuyerId(id); }\n"
                "  @GetMapping(\"/near\") Object near(String n) { return orders.near(n); }\n"
                "  @PostMapping(\"/mark\") void mark() { orders.mark(); }\n}\n"})
        self.assertEqual(found, {
            "GET /{id}": {"orders": "r", "customer": "r"}, "POST /": {"orders": "w", "order_line": "m"},
            "GET /{id}/lines": {"orders": "r", "customer": "r", "order_line": "m"}, "GET /count": {"orders": "r"},
            "GET /near": {"orders": "r", "order_line": "r", "customer": "r", "region": "r"}, "POST /mark": {"orders": "w"}})
        self.assertEqual(self.steps("GET /{id}"), {
            "OrderController.get": True, "OrderService.get": True, "OrderServiceImpl.get": True})
        self.assertEqual(self.data["tables"]["customer"]["derived"], True)
        self.assertEqual(self.data["tables"]["orders"]["model"], "Order")

    def test_what_is_always_read_along(self):
        found = self.chains({
            "Order": JPA + "@Entity public class Order {\n  private Long id;\n  private Buyer buyer;\n  private Shop shop;\n"
                "  @Id public Long getId() { return id; }\n  @ManyToOne public Buyer getBuyer() { return buyer; }\n"
                "  @ManyToOne(fetch = FetchType.LAZY) public Shop getShop() { return shop; }\n}\n",
            "Buyer": JPA + "@Entity public class Buyer { @Id Long id; String name; }\n",
            "Shop": JPA + "@Entity public class Shop { @Id Long id; @ManyToOne Buyer owner; }\n",
            "Orders": DATA + "public interface Orders extends JpaRepository<Order, Long> {\n"
                "  @Query(\"select o from Order o\") List<Order> a();\n  @Query(\"from Order o\") List<Order> b();\n"
                "  @Query(\"select o.id, count(o) from Order o group by o.id\") List<Object[]> c();\n"
                "  @Query(\"select o.shop from Order o\") List<Shop> d();\n"
                "  @Modifying @Query(\"delete from Order o where o.id = 1\") void e();\n}\n",
            "AController": WEB + "@RestController class AController {\n  Orders orders;\n"
                + "".join(f"  @GetMapping(\"/{x}\") void {x}() {{ orders.{x}(); }}\n" for x in "abcde")
                + "  @GetMapping(\"/f\") void f() { orders.findById(1L); }\n"
                "  @GetMapping(\"/g\") void g(Order o) { o.getShop().getOwner(); }\n}\n"})
        self.assertEqual({url[5:]: {n: h for n, h in t.items()} for url, t in found.items()}, {
            "a": {"order": "r", "buyer": "r"}, "b": {"order": "r", "buyer": "r"}, "c": {"order": "r"},
            "d": {"order": "r", "shop": "r", "buyer": "r"}, "e": {"order": "w"}, "f": {"order": "r", "buyer": "r"},
            "g": found["GET /g"]})
        self.assertIn("shop", found["GET /g"])

    def test_what_authorizes(self):
        guard = "import org.springframework.security.access.prepost.PreAuthorize;\n"
        found = self.chains({
            "Grant": JPA + "@Entity public class Grant { @Id Long id; }\n",
            "Role": JPA + "@Entity public class Role { @Id Long id; }\n",
            "Grants": DATA + "public interface Grants extends JpaRepository<Grant, Long> { }\n",
            "Roles": DATA + "public interface Roles extends JpaRepository<Role, Long> { }\n",
            "Asked": "import org.springframework.stereotype.Service;\n@Service(\"ss\") public class Asked {\n"
                "  Grants grants; Roles roles;\n  public boolean may(String a) { return grants.count() > 0; }\n"
                "  public boolean may(String a, String b) { return roles.count() > 0; }\n}\n",
            "Rule": "public interface Rule { boolean ok(Long id); }\n",
            "RuleImpl": "public class RuleImpl implements Rule {\n  Roles roles;\n"
                "  public boolean ok(Long id) { return roles.existsById(id); }\n}\n",
            "Config": "import org.springframework.context.annotation.*;\n@Configuration public class Config {\n"
                "  @Bean(\"rule\") public Rule make() { return new RuleImpl(); }\n}\n",
            "Admin": guard + "@PreAuthorize(\"@ss.may('admin')\") public @interface Admin { }\n",
            "AController": WEB + guard + "@RestController @PreAuthorize(\"@ss.may('x')\") class AController {\n"
                "  @GetMapping(\"/a\") void a() { }\n"
                "  @GetMapping(\"/b\") @PreAuthorize(\"@ss.may('x, (y', 'z')\") void b() { }\n"
                "  @GetMapping(\"/c\") @PreAuthorize(\"hasRole('x') and @rule.ok(#id)\") void c(Long id) { }\n"
                "  @GetMapping(\"/d\") @PreAuthorize(\"permitAll()\") void d() { }\n}\n",
            "BController": WEB + "@RestController class BController {\n"
                "  @GetMapping(\"/e\") @Admin void e() { }\n  @GetMapping(\"/f\") void f() { }\n}\n"})
        self.assertEqual({url[5:]: set(t) for url, t in found.items()}, {
            "a": {"grant"}, "b": {"role"}, "c": {"role"}, "d": set(), "e": {"grant"}, "f": set()})

    def test_the_table_between_from_the_other_side(self):
        found = self.chains({
            "User": JPA + "@Entity public class User {\n  @Id Long id;\n"
                "  @ManyToMany @JoinTable(name = \"user_role\") Set<Role> roles;\n  @OneToMany Set<Note> notes;\n}\n",
            "Role": JPA + "@Entity public class Role {\n  @Id Long id;\n"
                "  @ManyToMany(mappedBy = \"roles\", fetch = FetchType.EAGER) Set<User> users;\n}\n",
            "Note": JPA + "@Entity public class Note { @Id Long id; }\n",
            "Roles": DATA + "public interface Roles extends JpaRepository<Role, Long> { }\n",
            "AController": WEB + "@RestController class AController {\n  Roles roles;\n"
                "  @GetMapping(\"/a\") void a() { roles.findById(1L); }\n"
                "  @GetMapping(\"/b\") void b(User u) { u.getNotes(); }\n"
                "  @GetMapping(\"/c\") void c(Role r) { roles.save(r); }\n}\n"})
        self.assertEqual({t: h for t, h in found["GET /c"].items() if "w" in h or "m" in h}, {"role": found["GET /c"]["role"]})
        self.assertEqual(set(found["GET /a"]), {"role", "user", "user_role"})
        self.assertEqual(set(found["GET /b"]), {"note", "user_notes"})

    def test_the_declared_type_chooses_the_overload(self):
        one = JPA + "@Entity public class %s { @Id Long id; }\n"
        repo = DATA + "public interface %ss extends JpaRepository<%s, Long> { }\n"
        found = self.chains({
            **{n: one % n for n in ("Wide", "Slim", "Over")}, **{n + "s": repo % (n, n) for n in ("Wide", "Slim", "Over")},
            "Base": "public class Base {\n  Wides wides;\n  public void load(Object o) { wides.count(); }\n"
                "  public void turn(Object o) { wides.count(); }\n}\n",
            "Sub": "public class Sub extends Base {\n  Slims slims; Overs overs;\n"
                "  public void load(String s) { slims.count(); }\n  public void turn(Object o) { overs.count(); }\n}\n",
            "AController": WEB + "@RestController class AController {\n  Base kept = new Sub(); Wides wides; Slims slims;\n"
                "  void take(Base b) { wides.count(); }\n  void take(Sub s) { slims.count(); }\n"
                "  @GetMapping(\"/a\") void a() { Base b = new Sub(); b.load(\"x\"); }\n"
                "  @GetMapping(\"/b\") void b() { Sub b = new Sub(); b.load(\"x\"); }\n"
                "  @GetMapping(\"/c\") void c() { Base b = new Sub(); b.turn(\"x\"); }\n"
                "  @GetMapping(\"/d\") void d() { kept.load(\"x\"); }\n"
                "  @GetMapping(\"/e\") void e() { Base b = new Sub(); take(b); }\n}\n"})
        self.assertEqual({url[5:]: set(t) for url, t in found.items()}, {
            "a": {"wide"}, "b": {"slim"}, "c": {"over"}, "d": {"wide"}, "e": {"wide"}})

    def test_generic_class_and_its_child_in_one_file(self):
        found = self.chains({
            "User": JPA + "@Entity public class User { @Id Long id; }\n",
            "Note": JPA + "@Entity public class Note { @Id Long id; }\n",
            "Users": DATA + "public interface Users extends JpaRepository<User, Long> { }\n",
            "Notes": DATA + "public interface Notes extends JpaRepository<Note, Long> { }\n",
            "Child": WEB + "abstract class Base<T extends CrudRepository> {\n  T row; Users same;\n"
                "  @GetMapping(\"/a\") void a(T given) { given.count(); }\n  @GetMapping(\"/b\") void b() { row.count(); }\n"
                "  @GetMapping(\"/c\") void c() { same.count(); }\n}\n"
                "@RestController public class Child extends Base<Notes> {\n  Notes same;\n"
                "  @GetMapping(\"/d\") void d() { same.count(); }\n}\n"})
        self.assertEqual({url[5:]: set(t) for url, t in found.items()}, {
            "a": {"note"}, "b": {"note"}, "c": {"user"}, "d": {"note"}})

    def test_starts_that_a_class_takes_over(self):
        head = "import org.springframework.scheduling.annotation.Scheduled;\nimport org.springframework.stereotype.*;\n" \
            "import org.springframework.context.event.EventListener;\nimport org.quartz.*;\n"
        found = self.chains({
            "Users": DATA + "public interface Users extends JpaRepository<User, Long> { }\n",
            "Notes": DATA + "public interface Notes extends JpaRepository<Note, Long> { }\n",
            "User": JPA + "@Entity public class User { @Id Long id; }\n",
            "Note": JPA + "@Entity public class Note { @Id Long id; }\n",
            "Told": "public class Told { }\n",
            "Base": head + "public abstract class Base {\n  Notes notes;\n  protected abstract void work();\n"
                "  @Scheduled(fixedRate = 5) public void run() { work(); }\n"
                "  @EventListener public void on(Told t) { notes.count(); }\n}\n",
            "One": head + "@Component public class One extends Base { Users users; protected void work() { users.count(); } }\n",
            "Two": head + "@Component public class Two extends Base { protected void work() { } public void run() { } }\n",
            "Plain": head + "public class Plain extends Base { protected void work() { } }\n",
            "Work": head + "public abstract class Work implements Job {\n"
                "  public void execute(JobExecutionContext c) { go(); }\n  abstract void go();\n}\n",
            "Mine": head + "public class Mine extends Work { Users users; void go() { users.count(); } }\n",
            "AController": WEB + "import org.springframework.context.ApplicationEventPublisher;\n"
                "@RestController class AController {\n  ApplicationEventPublisher p;\n"
                "  @GetMapping(\"/a\") void a() { p.publishEvent(new Told()); }\n}\n"})
        self.assertEqual({k: set(t) for k, t in found.items()}, {
            "定时 One.run": {"user"}, "任务 Mine.execute": {"user"}, "GET /a": {"note"}})

    def test_listener_of_several_events(self):
        event = "public class %s { }\n"
        found = self.chains({
            "Made": event % "Made", "Gone": event % "Gone", "Moved": event % "Moved",
            "User": JPA + "@Entity public class User { @Id Long id; }\n",
            "Note": JPA + "@Entity public class Note { @Id Long id; }\n",
            "Users": DATA + "public interface Users extends JpaRepository<User, Long> { }\n",
            "Notes": DATA + "public interface Notes extends JpaRepository<Note, Long> { }\n",
            "Ears": "import org.springframework.context.event.EventListener;\nimport org.springframework.stereotype.*;\n"
                "@Component public class Ears {\n  Users users; Notes notes;\n"
                "  @EventListener({Made.class, Gone.class}) public void a() { users.count(); }\n"
                "  @EventListener(classes = {Gone.class, Moved.class}) public void b(Object o) { notes.count(); }\n}\n",
            "AController": WEB + "import org.springframework.context.ApplicationEventPublisher;\n"
                "@RestController class AController {\n  ApplicationEventPublisher p;\n"
                + "".join(f"  @GetMapping(\"/{x}\") void {x.lower()}() {{ p.publishEvent(new {x}()); }}\n"
                          for x in ("Made", "Gone", "Moved")) + "}\n"})
        self.assertEqual({url[5:]: set(t) for url, t in found.items()}, {
            "Made": {"user"}, "Gone": {"user", "note"}, "Moved": {"note"}})

    def test_tables_of_a_family(self):
        def entities(how):
            root = f'@Entity @Inheritance(strategy = InheritanceType.{how}) public class Root {{ @Id Long id; }}\n'
            return {"Root": JPA + root, "Middle": JPA + "@Entity public class Middle extends Root { }\n",
                    "Leaf": JPA + "@Entity public class Leaf extends Middle { }\n"}
        for how, saved, read in (("JOINED", {"root", "middle", "leaf"}, {"root", "middle", "leaf"}),
                                 ("TABLE_PER_CLASS", {"leaf"}, {"root", "middle", "leaf"}),
                                 ("SINGLE_TABLE", {"root"}, {"root"})):
            found = self.chains({
                **entities(how), "Leaves": DATA + "public interface Leaves extends JpaRepository<Leaf, Long> { }\n",
                "Roots": DATA + "public interface Roots extends JpaRepository<Root, Long> { }\n",
                "AController": WEB + "@RestController class AController {\n  Leaves leaves; Roots roots;\n"
                    "  @GetMapping(\"/a\") void a() { leaves.deleteById(1L); }\n"
                    "  @GetMapping(\"/b\") void b() { roots.findAll(); }\n}\n"})
            self.assertEqual((set(found["GET /a"]), set(found["GET /b"])), (saved, read), how)

    def test_calls_on_the_object_itself_choose_as_written(self):
        one = JPA + "@Entity public class %s { @Id Long id; }\n"
        repo = DATA + "public interface %ss extends JpaRepository<%s, Long> { }\n"
        found = self.chains({
            **{n: one % n for n in ("Wide", "Slim", "Over")}, **{n + "s": repo % (n, n) for n in ("Wide", "Slim", "Over")},
            "Base": WEB + "public abstract class Base {\n  Wides wides;\n  void load(Object o) { wides.count(); }\n"
                "  void turn(Object o) { wides.count(); }\n"
                "  @GetMapping(\"/a\") void a() { load(\"x\"); }\n  @GetMapping(\"/b\") void b() { this.load(\"x\"); }\n"
                "  @GetMapping(\"/c\") void c() { turn(\"x\"); }\n}\n",
            "AController": WEB + "@RestController public class AController extends Base {\n  Slims slims; Overs overs;\n"
                "  void load(String s) { slims.count(); }\n  void turn(Object o) { overs.count(); }\n"
                "  @GetMapping(\"/d\") void d() { load(\"x\"); }\n}\n"})
        self.assertEqual({url[5:]: set(t) for url, t in found.items()}, {
            "a": {"wide"}, "b": {"wide"}, "c": {"over"}, "d": {"slim"}})

    def test_the_constructor_above_runs_too(self):
        head = "import org.springframework.jdbc.core.JdbcTemplate;\n"
        found = self.chains({
            "Base": head + "public class Base {\n  JdbcTemplate db;\n  Base() { db.update(\"delete from audit\"); }\n"
                "  Base(int n) { db.update(\"delete from other\"); }\n}\n",
            "Empty": "public class Empty extends Base { Empty() { } }\n",
            "Full": head + "public class Full extends Empty { Full() { db.update(\"delete from own\"); } }\n",
            "Loop": "public class Loop extends Pool { Loop() { } }\nclass Pool extends Loop { Pool() { } }\n",
            "Told": head + "public class Told extends Base {\n  Told() { super(1); }\n  Told(int n) { this(); }\n}\n",
            "AController": WEB + "@RestController class AController {\n"
                "  @GetMapping(\"/a\") void a() { new Empty(); new Loop(); }\n  @GetMapping(\"/b\") void b() { new Full(); }\n"
                "  @GetMapping(\"/c\") void c() { new Told(2); }\n}\n"})
        self.assertEqual({url[5:]: set(t) for url, t in found.items()}, {
            "a": {"audit"}, "b": {"audit", "own"}, "c": {"other"}})

    def test_first_values_of_fields(self):
        head = "import org.springframework.jdbc.core.JdbcTemplate;\nimport java.util.*;\n"
        found = self.chains({
            "Db": head + "public class Db {\n  static JdbcTemplate db;\n"
                "  static int del(String t) { return db.update(\"delete from one_\" + t); }\n"
                + "".join(f"  static int {x}() {{ return db.update(\"delete from {x}\"); }}\n" for x in ("aa", "bb", "cc", "dd"))
                + "}\n",
            "Base": "public class Base { int n = Db.aa(); }\n",
            "Sub": head + "public class Sub extends Base {\n  List<String> all = new ArrayList<>();\n  int m;\n"
                "  { m = Db.bb(); }\n  static int once = Db.dd();\n}\n",
            "Box": "public class Box<T> { int k = Db.cc(); }\n",
            "Told": "public class Told extends Sub {\n  int k = Db.cc();\n  Told() { }\n  Told(int n) { this(); }\n}\n",
            "Plain": head + "public class Plain { List<String> all = new ArrayList<>(); Plain again = new Plain(); }\n",
            "AController": WEB + "@RestController class AController {\n"
                "  @GetMapping(\"/a\") void a() { new Sub(); }\n  @GetMapping(\"/b\") void b() { new Told(1); }\n"
                "  @GetMapping(\"/c\") void c() { new Plain(); }\n"
                "  @GetMapping(\"/d\") void d() { Supplier<Sub> s = Sub::new; s.get(); }\n"
                "  @GetMapping(\"/e\") void e() { Supplier<Box<String>> s = Box<String>::new; s.get(); }\n}\n"})
        self.assertEqual({url[5:]: set(t) for url, t in found.items()}, {
            "a": {"aa", "bb"}, "b": {"aa", "bb", "cc"}, "c": set(), "d": {"aa", "bb"}, "e": {"cc"}})

    def test_types_that_grow_without_end(self):
        head = "import org.springframework.jdbc.core.JdbcTemplate;\nimport java.util.*;\nimport java.util.function.*;\n"
        found = self.chains({
            "Box": head + "public class Box<T> {\n  Supplier<Box<List<T>>> next = Box<List<T>>::new;\n"
                "  static JdbcTemplate db;\n  int n = db.update(\"delete from aa\");\n"
                "  void walk() { db.update(\"delete from bb\"); new Box<List<T>>().walk(); }\n}\n",
            **{f"C{n}": f"public class C{n} {{ C{n + 1} next = new C{n + 1}(); }}\n" for n in range(300)},
            "C300": "public class C300 { Box<String> box = new Box<String>(); }\n",
            "A": WEB + "@RestController public class A {\n"
                "  @GetMapping(\"/a\") void a() { new Box<String>(); }\n"
                "  @GetMapping(\"/b\") void b() { new Box<String>().walk(); }\n"
                "  @GetMapping(\"/c\") void c() { new C0(); }\n}\n"})
        self.assertEqual({url[5:]: set(t) for url, t in found.items()}, {"a": {"aa"}, "b": {"aa", "bb"}, "c": {"aa"}})

    def test_fields_that_make_each_other(self):
        head = "import org.springframework.jdbc.core.JdbcTemplate;\nimport java.util.function.*;\n"
        for first, second in ("ab", "ba"):
            with self.subTest(first):
                found = self.chains({
                    "One": head + "public class One {\n  Supplier<Two> next = Two::new;\n  static JdbcTemplate db;\n"
                        "  int n = db.update(\"delete from aa\");\n}\n",
                    "Two": head + "public class Two { Supplier<One> next = One::new; }\n",
                    "A": WEB + "@RestController public class A {\n"
                        f"  @GetMapping(\"/{first}\") void x() {{ {'new One();' if first == 'a' else 'new Two().next.get();'} }}\n"
                        f"  @GetMapping(\"/{second}\") void y() {{ {'new One();' if second == 'a' else 'new Two().next.get();'} }}\n"
                        "}\n"})
                self.assertEqual({url[5:]: set(t) for url, t in found.items()}, {"a": {"aa"}, "b": {"aa"}})

    def test_a_result_map_of_another_file(self):
        head = "import org.apache.ibatis.annotations.Mapper;\n@Mapper public interface "
        xml = '<mapper namespace="shop.%s">\n%s\n</mapper>\n'
        found = self.chains({
            "Users": head + "Users { Object all(); Object old(); }\n", "Roles": head + "Roles { Object find(Long id); }\n",
            "src/main/resources/mapper/Common.xml": xml % ("Common",
                '<resultMap id="user" type="X"><collection property="r" select="shop.Roles.find"/></resultMap>\n'
                '<resultMap id="more" type="X" extends="user"><association property="n" select="note"/></resultMap>\n'
                '<select id="note">select * from notes</select>'),
            "src/main/resources/mapper/Users.xml": xml % ("Users",
                '<select id="all" resultMap="shop.Common.user">select * from users</select>\n'
                '<select id="old" resultMap="shop.Common.more">select * from old_users</select>'),
            "src/main/resources/mapper/Roles.xml": xml % ("Roles", '<select id="find">select * from roles</select>'),
            "AController": WEB + "@RestController class AController {\n  Users users;\n"
                "  @GetMapping(\"/a\") void a() { users.all(); }\n  @GetMapping(\"/b\") void b() { users.old(); }\n}\n"})
        self.assertEqual({url[5:]: set(t) for url, t in found.items()}, {
            "a": {"users", "roles"}, "b": {"old_users", "roles", "notes"}})

    def test_an_array_for_a_list_of_arguments(self):
        head = "import org.springframework.jdbc.core.JdbcTemplate;\n"
        found = self.chains({
            "Store": head + "public class Store {\n  JdbcTemplate db;\n"
                "  void load(Object o) { db.update(\"delete from one\"); }\n"
                "  void load(String... s) { db.update(\"delete from many\"); }\n}\n",
            "AController": WEB + "@RestController class AController {\n  Store store;\n"
                "  @GetMapping(\"/a\") void a(String[] s) { store.load(s); }\n"
                "  @GetMapping(\"/b\") void b(String s) { store.load(s); }\n"
                "  @GetMapping(\"/c\") void c(String s) { store.load(s, s); }\n"
                "  @GetMapping(\"/d\") void d() { store.load(); }\n}\n"})
        self.assertEqual({url[5:]: set(t) for url, t in found.items()}, {
            "a": {"many"}, "b": {"one"}, "c": {"many"}, "d": {"many"}})

    def test_mybatis(self):
        found = self.chains({
            "UserMapper": BATIS + "@Mapper public interface UserMapper {\n  User one(Long id);\n"
                "  @Select({\"select * from users u\", \"left join depts d on d.id = u.dept\"}) List<User> all();\n"
                "  @Delete(\"<script>delete from users <where> id = #{id}</where></script>\") int drop(Long id);\n"
                "  @SelectProvider(type = Texts.class, method = \"find\") List<User> find(String n);\n"
                "  void lost();\n}\n",
            "User": "public class User { Long id; }\n",
            "Texts": "public class Texts { public String find(String n) {\n"
                "  return new SQL() {{ SELECT(\"*\"); FROM(\"users u\"); LEFT_OUTER_JOIN(\"logins l on l.u = u.id\"); }}.toString(); } }\n",
            "src/main/resources/mapper/UserMapper.xml":
                "<?xml version=\"1.0\"?>\n<mapper namespace=\"shop.UserMapper\">\n"
                "  <resultMap id=\"r\" type=\"User\">\n    <collection property=\"roles\" select=\"roles\"/>\n  </resultMap>\n"
                "  <sql id=\"from\">from users_${year} u</sql>\n"
                "  <select id=\"one\" resultMap=\"r\">\n    select * <include refid=\"from\"/> join posts p on p.u = u.id\n"
                "    <where><if test=\"id != null\">u.id &lt; #{id}</if></where>\n  </select>\n"
                "  <select id=\"roles\">select * from roles</select>\n</mapper>\n",
            "UserController": WEB + "@RestController public class UserController {\n  @Resource UserMapper users;\n"
                "  @GetMapping(\"/one\") User one() { return users.one(1L); }\n"
                "  @GetMapping(\"/all\") Object all() { return users.all(); }\n"
                "  @DeleteMapping(\"/drop\") void drop() { users.drop(1L); }\n"
                "  @GetMapping(\"/find\") Object find() { return users.find(\"\"); }\n"
                "  @GetMapping(\"/lost\") void lost() { users.lost(); }\n}\n"})
        self.assertEqual(found, {
            "GET /one": {"<dynamic>": "r", "posts": "r", "roles": "r"}, "GET /all": {"users": "r", "depts": "r"},
            "DELETE /drop": {"users": "w"}, "GET /find": {"users": "r", "logins": "r"}, "GET /lost": {}})
        steps = {(s["name"], s["path"].rpartition(".")[2]): s for s in self.data["steps"]}
        self.assertEqual([s["line"] for s in steps["UserMapper.one", "xml"]["sql"]], [7])
        self.assertIn("u.id < ?", steps["UserMapper.one", "xml"]["sql"][0]["text"])
        self.assertEqual([u["what"] for u in steps["UserMapper.lost", "java"]["unknown"]],
                         ["UserMapper.lost（没有找到它的 SQL）"])

    def test_mybatis_plus_and_type_parameters(self):
        found = self.chains({
            "src/main/resources/application.yml": "mybatis-plus:\n  global-config:\n    db-config:\n      table-prefix: t_\n",
            "Item": PLUS + "public class Item { Long id; }\n",
            "Tag": PLUS + "@TableName(\"tags\") public class Tag { Long id; }\n",
            "BaseMapperX": PLUS + "public interface BaseMapperX<T> extends BaseMapper<T> {\n"
                "  default T first() { return selectList(null).get(0); }\n}\n",
            "ItemMapper": "public interface ItemMapper extends BaseMapperX<Item> {}\n",
            "TagMapper": "public interface TagMapper extends BaseMapperX<Tag> {}\n",
            "ItemService": PLUS + "public class ItemService extends ServiceImpl<ItemMapper, Item> {\n"
                "  public Item first() { return baseMapper.first(); }\n"
                "  public void drop() { lambdaUpdate().eq(Item::getId, 1).remove(); }\n}\n",
            "Crud": PLUS + "abstract class Crud<T, M extends BaseMapperX<T>> {\n  @Autowired protected M mapper;\n"
                "  @GetMapping(\"/first\") public T first() { return mapper.first(); }\n"
                "  @PostMapping(\"/\") public void add(T one) { mapper.insert(one); }\n}\n",
            "ItemController": WEB + "@RestController @RequestMapping(\"/items\")\n"
                "class ItemController extends Crud<Item, ItemMapper> {\n  @Autowired ItemService items;\n"
                "  @GetMapping(\"/all\") Object all() { return items.list(); }\n"
                "  @DeleteMapping(\"/\") void drop() { items.drop(); }\n}\n",
            "TagController": WEB + "@RestController @RequestMapping(\"/tags\")\n"
                "class TagController extends Crud<Tag, TagMapper> {}\n"})
        self.assertEqual(found, {
            "GET /items/first": {"t_item": "r"}, "POST /items": {"t_item": "w"}, "GET /items/all": {"t_item": "r"},
            "DELETE /items": {"t_item": "w"}, "GET /tags/first": {"tags": "r"}, "POST /tags": {"tags": "w"}})

    def test_one_of_several_classes(self):
        sender = "import org.springframework.stereotype.*;\n"
        store = "  JdbcTemplate jdbc;\n  public void send() { jdbc.update(\"insert into %s (x) values (1)\"); }\n}\n"
        found = self.chains({
            "Sender": "public interface Sender { void send(); }\n",
            "MailSender": sender + "@Component public class MailSender implements Sender {\n" + store % "mails",
            "SmsSender": sender + "@Component(\"sms\") public class SmsSender implements Sender {\n" + store % "texts",
            "src/test/java/shop/NoSender.java": "package shop;\npublic class NoSender implements Sender { public void send() {} }\n",
            "AController": WEB + "@RestController public class AController {\n  @Autowired List<Sender> all;\n"
                "  @Autowired @Qualifier(\"sms\") Sender one;\n  @Resource Sender mailSender;\n"
                "  @PostMapping(\"/all\") void all() { all.forEach(s -> s.send()); }\n"
                "  @PostMapping(\"/sms\") void sms() { one.send(); }\n"
                "  @PostMapping(\"/mail\") void mail() { mailSender.send(); }\n}\n"})
        self.assertEqual(found, {"POST /all": {"mails": "w?", "texts": "w?"}, "POST /sms": {"texts": "w"},
                                 "POST /mail": {"mails": "w"}})

    def test_sql_in_code(self):
        found = self.chains({
            "Names": "class Names { static final String LOG = \"audit\" + \"_log\"; }\n",
            "AController": WEB + "@RestController public class AController {\n  JdbcTemplate jdbc; EntityManager em;\n"
                "  static final String ONE = \"\"\"\n    select * from a\n    join b on b.id = a.id\"\"\";\n"
                "  @GetMapping(\"/one\") Object one() { log.info(\"delete from nothing\"); return jdbc.queryForList(ONE); }\n"
                "  @GetMapping(\"/two\") Object two(boolean x) {\n"
                "    StringBuilder sql = new StringBuilder(\"select * from \").append(Names.LOG);\n"
                "    if (x) sql.append(\" join c on 1 = 1\");\n    return jdbc.queryForList(sql.toString()); }\n"
                "  @GetMapping(\"/three\") Object three(String t) { return jdbc.queryForList(\"select 1 from \" + t); }\n"
                "  @PostMapping(\"/four\") void four(Thing t) { em.persist(t); }\n"
                "  @GetMapping(\"/five\") Object five() { return em.createQuery(\"from Thing t\").getResultList(); }\n}\n",
            "Thing": JPA + "@Entity public class Thing { @Id Long id; }\n"})
        self.assertEqual(found, {
            "GET /one": {"a": "r", "b": "r"}, "GET /two": {"audit_log": "r", "c": "r"}, "GET /three": {"<dynamic>": "r"},
            "POST /four": {"thing": "w"}, "GET /five": {"thing": "r"}})

    def test_what_else_starts_code(self):
        found = self.chains({
            "src/main/resources/application.properties": "jobs.cron=0 0 3 * * ?\ntopic=orders\n",
            "Jobs": "import org.springframework.scheduling.annotation.*;\n@Component public class Jobs {\n"
                "  JdbcTemplate jdbc;\n"
                "  @Scheduled(cron = \"${jobs.cron}\") public void clean() { jdbc.update(\"delete from old\"); }\n"
                "  @Scheduled(fixedRate = 5000) public void tick() {}\n"
                "  @KafkaListener(topics = {\"${topic}\", \"refunds\"}) public void take(String m) { jdbc.update(\"update stock set n = 1\"); }\n"
                "  @EventListener public void on(Placed e) { jdbc.update(\"insert into seen (x) values (1)\"); }\n"
                "  @Async public void later() { jdbc.update(\"insert into late (x) values (1)\"); }\n}\n",
            "Placed": "public record Placed(Long id) {}\n",
            "AController": WEB + "@RestController public class AController {\n  ApplicationEventPublisher events; Jobs jobs;\n"
                "  @PostMapping(\"/\") void place() { events.publishEvent(new Placed(1L)); jobs.later(); }\n}\n"})
        self.assertEqual(found, {"定时 Jobs.clean": {"old": "w"}, "定时 Jobs.tick": {}, "消息 Jobs.take": {"stock": "w"},
                                 "POST /": {"seen": "w", "late": "w"}})
        self.assertEqual([self.route(s)["trigger"] for s in ("定时 Jobs.clean", "定时 Jobs.tick", "消息 Jobs.take")],
                         ['cron = "0 0 3 * * ?"', "fixedRate = 5000", "orders、refunds"])
        handler = self.data["steps"][self.route("POST /")["handler"]]
        self.assertEqual({c["way"] for c in handler["calls"]}, {chain.FRAMEWORK, chain.ASYNC})

    def test_from_one_service_to_another(self):
        found = self.chains({
            "a/src/main/java/a/StockClient.java": "package a;\nimport org.springframework.cloud.openfeign.FeignClient;\n"
                + WEB + "@FeignClient(name = \"stock\", path = \"/stock\") public interface StockClient {\n"
                "  @GetMapping(\"/{id}\") int left(@PathVariable(\"id\") Long id);\n"
                "  @PostMapping(\"/gone\") void gone();\n}\n",
            "a/src/main/java/a/AController.java": "package a;\n" + WEB + "@RestController class AController {\n"
                "  StockClient stock;\n  @GetMapping(\"/a\") int a() { stock.gone(); return stock.left(1L); }\n}\n",
            "b/src/main/java/b/StockController.java": "package b;\n" + WEB
                + "@RestController @RequestMapping(\"/stock\") class StockController {\n  JdbcTemplate jdbc;\n"
                "  @GetMapping(\"/{item}\") int left(Long item) { return jdbc.queryForObject(\"select n from stock\", Integer.class); }\n}\n"})
        self.assertEqual(found, {"GET /a": {"stock": "r"}, "GET /stock/{item}": {"stock": "r"}})
        self.assertEqual([u["what"] for s in self.data["steps"] for u in s["unknown"]],
                         ["POST /stock/gone（请求别的服务，这个仓库里没有找到这个接口）"])

    def test_what_may_be_missing(self):
        self.chains({
            "AController": WEB + "import made.PetsApi;\n@RestController public class AController implements PetsApi {\n"
                "  public String pets() { return \"\"; }\n}\n",
            "Rest": "import jakarta.ws.rs.GET;\npublic class Rest { @GET public String x() { return \"\"; } }\n"})
        text = self.data["incomplete"]["text"]
        self.assertIn("AController.java:4", text)
        self.assertIn("JAX-RS", text)
        self.assertIn("用到了 Spring，但没有找到接口", text)

    def test_calls_not_known(self):
        self.chains({
            "Order": "public class Order { public int total() { return sum(); } int sum() { return 1; } }\n",
            "AController": WEB + "@RestController public class AController {\n"
                "  @GetMapping(\"/\") int a(Object o, Missing m) { var x = find(); m.total(); return x.total(); }\n"
                "  @GetMapping(\"/b\") int b(List<Order> all) { return all.stream().filter(o -> o.total() > 1)\n"
                "    .map(o -> o).findFirst().get().total(); }\n}\n"})
        self.assertEqual(self.steps("GET /b"), {"AController.b": True, "Order.total": True, "Order.sum": True})
        self.assertEqual([u["what"] for u in self.data["steps"][self.route("GET /")["handler"]]["unknown"]], ["….total"])

    def test_questions(self):
        self.repo.commit("PRD-1 orders", {
            "pom.xml": "<project/>\n",
            SRC + "Repo.java": "package shop;\npublic class Repo {\n  JdbcTemplate jdbc;\n"
                "  public void add() { jdbc.update(\"insert into orders (x) values (1)\"); }\n}\n",
            SRC + "Service.java": "package shop;\npublic interface Service { void add(); }\n",
            SRC + "ServiceImpl.java": "package shop;\n/**\n * Keeps orders.\n *\n * @author x\n */\n@Service\n"
                "public class ServiceImpl implements Service {\n  Repo repo;\n  public void add() { repo.add(); }\n}\n",
            SRC + "Unused.java": "package shop;\npublic class Unused { void x() {} }\n",
            SRC + "Rates.java": "package shop;\npublic class Rates { static int start() { return 1; } }\n",
            SRC + "Keeper.java": "package shop;\npublic class Keeper { static int n = Rates.start(); }\n",
            SRC + "AController.java": "package shop;\n" + WEB + "@RestController public class AController {\n"
                "  Service service;\n  @PostMapping(\"/orders\") void add() { service.add(); }\n}\n",
            "src/test/java/shop/RepoTest.java": "package shop;\nclass RepoTest { @Test void adds() { new Repo().add(); } }\n",
            "reqkb.json": json.dumps({"languages": ["java"], "entries": {}, "capabilities": [{"id": "c", "name": "C", "about": "x"}],
                                      "requirements": {"PRD-1": {"goal": "g", "capability": "c"}}})})
        answer = json.loads(self.ask("impact", SRC + "Repo.java", "--json"))
        self.assertEqual([u["path"] for u in answer["used_by"]["code"]], [SRC + "ServiceImpl.java"])
        self.assertEqual([u["path"] for u in answer["used_by"]["tests"]], ["src/test/java/shop/RepoTest.java"])
        self.assertEqual([(e["method"], e["url"]) for e in answer["endpoints"]], [("POST", "/orders")])
        self.assertEqual(answer["state"], "on")
        self.assertEqual(json.loads(self.ask("impact", SRC + "Unused.java", "--json"))["state"], "off")
        answer = json.loads(self.ask("impact", SRC + "Rates.java", "--json"))
        self.assertEqual([u["path"] for u in answer["used_by"]["code"]], [SRC + "Keeper.java"])
        answer = json.loads(self.ask("impact", SRC + "ServiceImpl.java", "--json"))
        self.assertEqual((answer["about"], answer["state"]), ("Keeps orders.", "on"))
        self.assertIn("写表 orders", self.ask("chain", "POST /orders"))
        self.assertIn("POST /orders", self.ask("impact", "PRD-1"))

    def test_a_class_that_only_holds_data(self):
        self.repo.commit("x", {
            SRC + "Form.java": "package shop;\npublic class Form {\n  private String name;\n  private int n;\n"
                "  public String getName() { return name; }\n  public int getN() { return n; }\n}\n",
            SRC + "AController.java": "package shop;\n" + WEB + "@RestController public class AController {\n"
                "  @PostMapping(\"/a\") String a(@RequestBody Form form) { return form.getName(); }\n"
                "  @PostMapping(\"/b\") void b(@RequestBody Form form) {}\n  @GetMapping(\"/c\") void c() {}\n}\n"})
        questions = [(SRC + "Form.java", ["/a", "/b"]), ("Form.getName", ["/a"]), ("Form.getN", [])]
        for what, expected in questions:
            with self.subTest(what):
                answer = json.loads(self.ask("impact", what, "--json"))
                self.assertEqual([e["url"] for e in answer["endpoints"]], expected)
        # With a getter that does more, it is a step of one of the two.
        self.repo.commit("y", {
            SRC + "Form.java": "package shop;\npublic class Form {\n  private String name;\n"
                "  public String getName() { return clean(name); }\n  String clean(String x) { return x.trim(); }\n}\n",
            SRC + "BController.java": "package shop;\n" + WEB + "@RestController public class BController {\n"
                "  Form last;\n  @GetMapping(\"/d\") void d() {}\n}\n"})
        for what, expected in questions[:2]:
            with self.subTest(what, more=True):
                answer = json.loads(self.ask("impact", what, "--json"))
                self.assertEqual([e["url"] for e in answer["endpoints"]], expected)

    def test_a_front_end_and_java(self):
        self.repo.commit("x", {
            "web/index.html": "<script type=\"module\" src=\"./main.js\"></script>\n",
            "web/main.js": "fetch(`/api/items/${id}`, { method: 'DELETE' });\nfetch('/api/none');\n",
            SRC + "ItemController.java": "package shop;\n" + WEB + "@RestController @RequestMapping(\"/api/items\")\n"
                "public class ItemController {\n  JdbcTemplate jdbc;\n  @DeleteMapping(\"/{id}\") void drop(Long id) {\n"
                "    jdbc.update(\"delete from items where id = ?\", id); }\n}\n"})
        build_snapshot(str(self.root), self.db, languages=["java", "javascript"])
        with Snapshot(self.db) as snapshot:
            data = chain.build_chains(snapshot)
        page = next(r for r in data["routes"] if r["kind"] == "page")
        self.assertEqual({n: sorted(t["how"]) for n, t in chain.tables_of(data, page).items()}, {"items": ["write"]})
        self.assertEqual(len(data["requests"]["unmatched"]), 1)

    def test_reusing_what_was_read(self):
        self.chains({"AController": WEB + "@RestController public class AController {\n  Repo repo;\n"
                     "  @GetMapping(\"/\") void a() { repo.a(); }\n}\n",
                     "Repo": "public class Repo { JdbcTemplate j; void a() { j.update(\"delete from a\"); } }\n"})
        files = {SRC + "Repo.java": "package shop;\npublic class Repo { JdbcTemplate j; void a() { j.update(\"delete from b\"); } }\n"}
        self.repo.commit("y", files)
        self.assertEqual(build_snapshot(str(self.root), self.db, languages=["java"]), {"read": 1, "reused": 1})
        with Snapshot(self.db) as snapshot:
            again = chain.build_chains(snapshot)
        build_snapshot(str(self.root), self.db, languages=["java"], reuse=False)
        with Snapshot(self.db) as snapshot:
            self.assertEqual(chain.build_chains(snapshot), again)
        self.assertEqual(list(again["tables"]), ["b"])

    def test_not_enabled(self):
        self.repo.commit("x", {SRC + "A.java": "package shop;\nclass A {}\n"})
        build_snapshot(str(self.root), self.db)
        with Snapshot(self.db) as snapshot:
            data = chain.build_chains(snapshot)
        self.assertEqual(data["not_enabled"], ["java"])
        self.assertIn("--language java", chain.summary(data))


if __name__ == "__main__":
    unittest.main()
