// Generate the Windows shortcut icon from the same geometric mark used in the app.
using System;
using System.IO;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Collections.Generic;
class Mark {
    static byte[] Png(int size) {
        using (var image=new Bitmap(size,size,PixelFormat.Format32bppArgb))
        using (var g=Graphics.FromImage(image))
        using (var memory=new MemoryStream())
        using (var main=new SolidBrush(Color.FromArgb(84,118,249)))
        using (var cap=new SolidBrush(Color.FromArgb(162,211,255)))
        using (var fill=new LinearGradientBrush(new PointF(11,11),new PointF(25,27),
                                                Color.FromArgb(28,67,205),Color.FromArgb(133,189,255))) {
            g.SmoothingMode=SmoothingMode.AntiAlias;
            g.ScaleTransform(size/36f,size/36f);
            g.FillPolygon(main,new PointF[]{new PointF(3,10.8f),new PointF(10.6f,6),new PointF(10.6f,24.7f),new PointF(3,29.6f)});
            g.FillPolygon(main,new PointF[]{new PointF(25.4f,11.3f),new PointF(33,6.4f),new PointF(33,25.2f),new PointF(25.4f,30)});
            g.FillPolygon(fill,new PointF[]{new PointF(10.4f,6),new PointF(17.9f,10.6f),new PointF(25.6f,20.9f),
                                             new PointF(25.6f,30),new PointF(18.1f,25.4f),new PointF(10.4f,15.1f)});
            g.FillPolygon(cap,new PointF[]{new PointF(3,10.8f),new PointF(10.6f,6),new PointF(10.6f,15.1f)});
            g.FillPolygon(cap,new PointF[]{new PointF(33,25.2f),new PointF(25.4f,30),new PointF(25.4f,20.9f)});
            image.Save(memory,ImageFormat.Png);
            return memory.ToArray();
        }
    }
    static void Main(string[] args) {
        var sizes=new int[]{16,24,32,48,64,128,256};
        var blobs=new List<byte[]>();
        using (var w=new BinaryWriter(File.Create(args[0]))) {
            w.Write((ushort)0); w.Write((ushort)1); w.Write((ushort)sizes.Length);
            int offset=6+16*sizes.Length;
            foreach (var n in sizes) {
                var bytes=Png(n);
                w.Write((byte)n); w.Write((byte)n); w.Write((ushort)0);
                w.Write((ushort)1); w.Write((ushort)32);
                w.Write(bytes.Length); w.Write(offset);
                offset+=bytes.Length;
                blobs.Add(bytes);
            }
            foreach (var b in blobs) w.Write(b);
        }
    }
}
