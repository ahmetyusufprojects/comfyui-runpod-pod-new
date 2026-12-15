import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { ProductionWorkspace } from "./ProductionWorkspace";
import type { ProductionApi } from "../../lib/api/client";

afterEach(()=>cleanup());
function fakeApi(overrides: Partial<ProductionApi> = {}): ProductionApi {
  return {
    setup: vi.fn().mockResolvedValue({ kurulu:true, runpod:true }),
    me: vi.fn().mockResolvedValue({ kullanici:"synthetic", rol:"user" }),
    vault: vi.fn().mockResolvedValue({ acik:true }),
    status: vi.fn().mockResolvedValue({ model_instances:[
      { id:"image-one", family:"z_image", name:"Z Image · hazır", engine:"comfy", ready:true },
      { id:"image-wait", family:"krea2", name:"Krea · kuruluyor", engine:"comfy", ready:false },
      { id:"wan-one", family:"wan22_video", name:"Wan video · hazır", engine:"comfy", ready:true },
    ] }),
    settings: vi.fn().mockResolvedValue({}),
    post: vi.fn().mockResolvedValue({ is_id:"synthetic-job" }),
    get: vi.fn().mockResolvedValue({ durum:"calisiyor", ilerleme:{ yuzde:10 } }),
    ...overrides,
  };
}
async function ready(api: ProductionApi) {
  render(<ProductionWorkspace api={api}/>);
  await screen.findByRole("button",{name:"Geçmiş"});
}

describe("React üretim alanı",()=>{
  it("ilk çalıştırmada ilk hesap formunu sunar",async()=>{
    const api=fakeApi({setup:vi.fn().mockResolvedValue({kurulu:false})});
    render(<ProductionWorkspace api={api}/>);
    expect(await screen.findByRole("heading",{name:"İlk hesabını oluştur"})).toBeInTheDocument();
    expect(screen.getByLabelText("Kullanıcı adı")).toBeRequired();
  });

  it("giriş ve kasa kilidi durumlarını ayırır ve parolayı göstermeyi sunar",async()=>{
    const loginApi=fakeApi({me:vi.fn().mockRejectedValue(new Error("Sunucu HTTP 401 yanıtı verdi."))});
    const {unmount}=render(<ProductionWorkspace api={loginApi}/>);
    expect(await screen.findByRole("heading",{name:"Tekrar hoş geldin"})).toBeInTheDocument();
    unmount();
    const vaultApi=fakeApi({vault:vi.fn().mockResolvedValue({acik:false,kasa_var:true})});
    render(<ProductionWorkspace api={vaultApi}/>);
    expect(await screen.findByRole("heading",{name:"Kasayı aç"})).toBeInTheDocument();
    expect(screen.getByLabelText("Kasa parolası")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button",{name:"Parolayı göster"}));
    expect(screen.getByLabelText("Kasa parolası")).toHaveAttribute("type","text");
  });

  it("görsel/video seçimini ve sunucu hazır durumunu yansıtır",async()=>{
    await ready(fakeApi());
    const headerModes=within(screen.getByRole("group",{name:"Üretim türü"}));
    expect(headerModes.getByRole("button",{name:"Görsel",pressed:true})).toBeInTheDocument();
    fireEvent.click(headerModes.getByRole("button",{name:"Video",pressed:false}));
    expect(headerModes.getByRole("button",{name:"Video",pressed:true})).toBeInTheDocument();
    await waitFor(()=>expect(screen.getByLabelText("Video modeli")).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button",{name:"Geçmiş"}));
    const historyPanel = screen.getByRole("complementary",{name:"Görsel geçmişi"});
    expect(historyPanel).toBeVisible();
    fireEvent.keyDown(window,{key:"Escape"});
    expect(historyPanel).not.toBeVisible();
    fireEvent.click(headerModes.getByRole("button",{name:"Görsel",pressed:false}));
    const pendingModel = screen.getByLabelText("Görsel modeli").querySelector('option[value="image-wait"]');
    expect(pendingModel).toBeInTheDocument();
    expect(pendingModel).toHaveTextContent("indirilmedi");
  });

  it("prompt odağında tam ekrana geçmeden kontrolleri korur, satır sayısını artırır ve Escape ile kapatır",async()=>{
    await ready(fakeApi());
    const prompt=screen.getByRole("textbox",{name:"İsteğini yaz"});
    fireEvent.click(screen.getByRole("button",{name:"Ek seçenekler"}));
    expect(prompt).toHaveAttribute("rows","1");
    fireEvent.focus(prompt);
    expect(prompt.closest(".composer")).toHaveClass("composer--prompt-focused");
    expect(prompt.closest(".composer")).not.toHaveClass("composer--prompt-editing");
    expect(prompt).toHaveAttribute("rows","4");
    expect(screen.getByRole("button",{name:"Referans ekle"}).parentElement).not.toHaveClass("is-hidden");
    expect(screen.getByRole("button",{name:"Üretim ayarları"})).not.toHaveClass("is-hidden");
    expect(screen.getByRole("button",{name:"Üret"})).toBeInTheDocument();
    expect(screen.getByRole("button",{name:"Durdur"})).not.toHaveClass("is-hidden");
    fireEvent.keyDown(prompt,{key:"Escape"});
    expect(prompt.closest(".composer")).not.toHaveClass("composer--prompt-focused");
  });

  it("eski istek alanlarıyla kuyruğa gönderir ve durdurma çağrısı yapar",async()=>{
    const api=fakeApi({get:()=>new Promise(()=>undefined)});
    await ready(api);
    fireEvent.change(screen.getByLabelText("İsteğini yaz"),{target:{value:"A quiet forest at dawn"}});
    fireEvent.click(screen.getByRole("button",{name:"Üret"}));
    await waitFor(()=>expect(api.post).toHaveBeenCalledWith("/api/kuyruk",expect.objectContaining({
      prompt:"A quiet forest at dawn",negative:"",model:"z_image",image_model:"z_image",model_instance:"image-one",
      width:1024,height:1024,max_side:1024,is_tipi:"goruntu-uretim",image_base64:"",image_mime:"image/jpeg",prompt_destek:false,prompt_ceviri:false,
    })));
    const stop=await screen.findByRole("button",{name:/durdur/i});
    fireEvent.click(stop);
    await waitFor(()=>expect(api.post).toHaveBeenCalledWith("/api/is/iptal",{is_id:"synthetic-job"}));
  });

  it("üretim geçmişinde küçük resimlerle arama ve favori filtresini açar, seçilen görseli sahnede gösterir",async()=>{
    const api=fakeApi({
      get:vi.fn().mockImplementation((path:string)=>path.startsWith("/api/gecmis?")
        ? Promise.resolve({ toplam:1, kayitlar:[{ kayit:"synthetic-record", dosya:"synthetic.png", tur:"goruntu", url:"/gecmis/synthetic.png", thumb:"/gecmis/synthetic-thumb.jpg", prompt:"Sentetik test sahnesi", model:"z_image", yildiz:false }] })
        : Promise.resolve({ durum:"calisiyor", ilerleme:{oran:0} })),
    });
    await ready(api);
    fireEvent.click(screen.getByRole("button",{name:"Geçmiş"}));
    const thumbnail = await screen.findByRole("button",{name:"Görseli aç"});
    expect(thumbnail.querySelector("img")).not.toBeNull();
    expect(screen.queryByText("Sentetik test sahnesi")).not.toBeInTheDocument();
    expect(thumbnail.querySelector("img")).toHaveAttribute("src","/gecmis/synthetic-thumb.jpg");
    fireEvent.click(screen.getByRole("button",{name:"Yalnızca favoriler"}));
    await waitFor(()=>expect(api.get).toHaveBeenCalledWith(expect.stringContaining("favoriler=1"),expect.any(AbortSignal)));
    fireEvent.click(thumbnail);
    expect(document.querySelector(".media-stage__media")).toHaveAttribute("src","/gecmis/synthetic.png");
    expect(document.querySelector("#production-history-panel")).toHaveAttribute("hidden");
  });

  it("composer ayar düğmesi üretim ayarlarını açar ve negatif prompt burada düzenlenir",async()=>{
    const api=fakeApi();
    const onOpenLibrary=vi.fn();
    render(<ProductionWorkspace api={api} embedded onOpenLibrary={onOpenLibrary}/>);
    await screen.findByRole("button",{name:"Geçmiş"});
    fireEvent.click(screen.getByRole("button",{name:"Ek seçenekler"}));
    fireEvent.click(screen.getByRole("button",{name:"Üretim ayarları"}));
    expect(screen.getByRole("complementary",{name:"Üretim ayarları"})).toHaveClass("is-open");
    const negativePrompt=screen.getByRole("textbox",{name:"Negatif prompt"});
    fireEvent.change(negativePrompt,{target:{value:"blur, artifacts"}});
    expect(negativePrompt).toHaveValue("blur, artifacts");
  });

  it("referans seçimini ve önizlemesini gösterir",async()=>{
    const api=fakeApi();
    const onOpenLibrary=vi.fn();
    render(<ProductionWorkspace api={api} embedded onOpenLibrary={onOpenLibrary}/>);
    await screen.findByRole("button",{name:"Geçmiş"});
    fireEvent.click(screen.getByRole("button",{name:"Ek seçenekler"}));
    fireEvent.click(screen.getByRole("button",{name:"Referans ekle"}));
    fireEvent.click(screen.getByRole("button",{name:/Kütüphaneden seç/}));
    expect(onOpenLibrary).toHaveBeenCalledOnce();
    const file=new File(["synthetic image"],"synthetic-reference.png",{type:"image/png"});
    fireEvent.change(screen.getByLabelText("Referans fotoğrafı seç"),{target:{files:[file]}});
    expect(await screen.findByAltText("1. referans önizlemesi")).toBeInTheDocument();
  });

  it("Prompt Stüdyosu hızlı üretim çağrısını seçili üretim ayarlarıyla kuyruğa alır",async()=>{
    const api=fakeApi({get:vi.fn().mockResolvedValue({durum:"calisiyor",ilerleme:{oran:0}})});
    let quickGenerate:((prompt:string,negative:string,files:File[])=>void)|null=null;
    render(<ProductionWorkspace api={api} embedded registerQuickGenerate={handler=>{if(handler)quickGenerate=handler;}}/>);
    await screen.findByRole("button",{name:"Geçmiş"});
    await waitFor(()=>expect(quickGenerate).toBeTypeOf("function"));
    act(()=>quickGenerate?.("Quick prompt","blur",[]));
    await waitFor(()=>expect(api.post).toHaveBeenCalledWith("/api/kuyruk",expect.objectContaining({
      prompt:"Quick prompt",negative:"blur",model:"z_image",image_model:"z_image",is_tipi:"goruntu-uretim",
    })));
  });

  it("üretim sonucu videosunun sunucu kapağını kullanır",async()=>{
    const api=fakeApi({
      get:vi.fn().mockResolvedValue({
        durum:"bitti", ilerleme:{oran:1},
        sonuc:{video_url:"/gecmis/test-video.mp4",video_poster_url:"/gecmis/test-video_poster.jpg"},
      }),
    });
    await ready(api);
    fireEvent.click(within(screen.getByRole("group",{name:"Üretim türü"})).getByRole("button",{name:"Video"}));
    fireEvent.change(screen.getByLabelText("İsteğini yaz"),{target:{value:"A short synthetic clip"}});
    fireEvent.click(screen.getByRole("button",{name:"Üret"}));
    await waitFor(()=>expect(document.querySelector("video")).toHaveAttribute("poster","/gecmis/test-video_poster.jpg"));
  });
});
